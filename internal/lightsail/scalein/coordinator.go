package scalein

import (
	"context"
	"errors"
	"fmt"
	"regexp"
	"time"

	"gorm.io/gorm"

	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/registry"
)

const (
	DrainGracePeriod   = 30 * time.Second
	leaseDuration      = 45 * time.Second
	stepTimeout        = 30 * time.Second
	persistenceTimeout = 5 * time.Second
)

var (
	ErrProviderUnavailable  = errors.New("Lightsail scale-in provider is unavailable")
	ErrPanelUnavailable     = errors.New("Lightsail scale-in panel is unavailable")
	ErrAccountIdentity      = errors.New("Lightsail cleanup account identity could not be verified")
	ErrResourceIdentity     = errors.New("Lightsail cleanup resource could not be verified")
	ErrProviderRead         = errors.New("Lightsail cleanup resource could not be read")
	ErrDeleteOutcomeUnknown = errors.New("Lightsail delete outcome is unknown")
	ErrCleanupState         = errors.New("Lightsail cleanup state could not be verified")
	ErrPanelDrain           = errors.New("Lightsail panel drain could not be verified")
	ErrPanelTraffic         = errors.New("Lightsail final panel traffic could not be collected")
	ErrPanelCleanup         = errors.New("Lightsail panel cleanup could not be applied")
	ErrTrafficActive        = errors.New("Lightsail node still reports active traffic")

	accountIDPattern   = regexp.MustCompile(`^[0-9]{12}$`)
	resourceIDPattern  = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$`)
	operationIDPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`)
)

type Scope struct {
	AccountID   string
	ProfileName string
	Region      string
}

type CloudInstance struct {
	ID   string
	Name string
	Tags map[string]string
}

// Provider 以指定账号、配置和地区访问云端。GetInstance 仅在确认指定实例缺失时返回 false、nil。
// DeleteInstance 必须核对仍为同一资源，并且在结果未知时不得自动重试。
type Provider interface {
	AccountID(ctx context.Context, profileName string) (string, error)
	GetInstance(ctx context.Context, scope Scope, name string) (CloudInstance, bool, error)
	DeleteInstance(ctx context.Context, scope Scope, instance CloudInstance) (operationID string, err error)
}

// Panel 在协调器提供的事务中写入本地变更。尾流量读取与应用分开，读取过程中无需占用数据库事务。
type Panel interface {
	SerializeMutation(apply func() error) error
	Drain(tx *gorm.DB, intent model.LightsailCleanupIntent) error
	PrepareFinalTraffic(ctx context.Context, intent model.LightsailCleanupIntent) (func(*gorm.DB) error, error)
	VerifyDrain(tx *gorm.DB, intent model.LightsailCleanupIntent) error
	Cleanup(tx *gorm.DB, intent model.LightsailCleanupIntent) error
	Invalidate(nodeID int)
}

type Coordinator struct {
	store    *registry.Store
	provider Provider
	panel    Panel
	now      func() time.Time
}

func New(store *registry.Store, provider Provider, panel Panel, now func() time.Time) *Coordinator {
	if now == nil {
		now = time.Now
	}
	return &Coordinator{store: store, provider: provider, panel: panel, now: now}
}

// Reserve 固定登记和面板关系，云端归属在开始摘流前另外核对。
func (c *Coordinator) Reserve(ctx context.Context, request registry.CleanupRequest) (model.LightsailCleanupIntent, error) {
	return c.store.BeginCleanupContext(ctx, request)
}

// Step 在有限期租约内推进一个缩容阶段。持久化删除标记之后，接管者只核对云端结果。
func (c *Coordinator) Step(ctx context.Context, id int) (intent model.LightsailCleanupIntent, err error) {
	if c.provider == nil {
		return intent, ErrProviderUnavailable
	}
	if c.panel == nil {
		return intent, ErrPanelUnavailable
	}
	workCtx, cancel := context.WithTimeout(ctx, stepTimeout)
	defer cancel()
	intent, claimed, err := c.store.ClaimCleanup(workCtx, id, c.now(), leaseDuration)
	if err != nil {
		return intent, err
	}
	if !claimed {
		return c.store.GetCleanup(workCtx, id)
	}
	generation := intent.LeaseGeneration
	defer func() {
		// 调用方取消时仍可短时释放自己的租约。超时后由下一位工作者接管。
		releaseCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), persistenceTimeout)
		defer cancel()
		if releaseErr := c.store.ReleaseCleanup(releaseCtx, id, generation); releaseErr != nil {
			err = errors.Join(err, releaseErr)
		}
	}()
	return c.stepClaimed(workCtx, intent)
}

// Resume 读取限定数量的待清理意图，逐个推进。单个意图失败不影响其他意图。
func (c *Coordinator) Resume(ctx context.Context, limit int) error {
	pending, err := c.store.PendingCleanup(ctx, limit)
	if err != nil {
		return err
	}
	var failures []error
	for _, intent := range pending {
		if err := ctx.Err(); err != nil {
			failures = append(failures, err)
			break
		}
		if _, err := c.Step(ctx, intent.Id); err != nil {
			failures = append(failures, fmt.Errorf("Lightsail cleanup intent %d: %w", intent.Id, err))
		}
	}
	return errors.Join(failures...)
}

func (c *Coordinator) stepClaimed(ctx context.Context, intent model.LightsailCleanupIntent) (model.LightsailCleanupIntent, error) {
	if intent.Phase != registry.CleanupPrepared && !resourceIDPattern.MatchString(intent.CloudResourceID) {
		return intent, ErrCleanupState
	}
	switch intent.Phase {
	case registry.CleanupPrepared:
		return c.drain(ctx, intent)
	case registry.CleanupDrained:
		return c.collectTraffic(ctx, intent)
	case registry.CleanupTrafficCollected:
		return c.submitDelete(ctx, intent)
	case registry.CleanupDeleteRequested:
		_, _, found, err := c.readInstance(ctx, intent)
		if err != nil || found {
			return intent, err
		}
		return c.advance(ctx, intent, registry.CleanupInstanceDeleted, registry.CleanupProgress{}, nil)
	case registry.CleanupInstanceDeleted:
		apply := func(tx *gorm.DB) error { return c.panel.Cleanup(tx, intent) }
		updated, err := c.advancePanel(ctx, intent, registry.CleanupPanelCleaned, registry.CleanupProgress{}, panelWrite(apply, ErrPanelCleanup))
		if err == nil {
			c.panel.Invalidate(intent.NodeID)
		}
		return updated, err
	case registry.CleanupPanelCleaned:
		c.panel.Invalidate(intent.NodeID)
		return c.advance(ctx, intent, registry.CleanupComplete, registry.CleanupProgress{}, nil)
	default:
		return intent, ErrCleanupState
	}
}

func (c *Coordinator) drain(ctx context.Context, intent model.LightsailCleanupIntent) (model.LightsailCleanupIntent, error) {
	_, instance, found, err := c.readInstance(ctx, intent)
	if err != nil {
		return intent, err
	}
	if !found {
		return intent, ErrResourceIdentity
	}
	progress := registry.CleanupProgress{ResourceID: instance.ID, DrainUntil: c.now().Add(DrainGracePeriod).UnixMilli()}
	apply := func(tx *gorm.DB) error { return c.panel.Drain(tx, intent) }
	updated, err := c.advancePanel(ctx, intent, registry.CleanupDrained, progress, panelWrite(apply, ErrPanelDrain))
	if err == nil {
		c.panel.Invalidate(intent.NodeID)
	}
	return updated, err
}

func (c *Coordinator) collectTraffic(ctx context.Context, intent model.LightsailCleanupIntent) (model.LightsailCleanupIntent, error) {
	if intent.DrainUntil == 0 {
		return intent, ErrCleanupState
	}
	// 摘流与缓存失效之间退出后，接管者会重新发出失效信号。
	c.panel.Invalidate(intent.NodeID)
	if c.now().UnixMilli() < intent.DrainUntil {
		return intent, nil
	}
	_, _, found, err := c.readInstance(ctx, intent)
	if err != nil {
		return intent, err
	}
	if !found {
		return intent, ErrResourceIdentity
	}
	apply, err := c.readTail(ctx, intent)
	if err != nil || apply == nil {
		return intent, err
	}
	return c.advancePanel(ctx, intent, registry.CleanupTrafficCollected, registry.CleanupProgress{}, apply)
}

func (c *Coordinator) submitDelete(ctx context.Context, intent model.LightsailCleanupIntent) (model.LightsailCleanupIntent, error) {
	// 重启或调度等待期间仍可能有新的流量。删除前再次确认节点空闲并归集尾流量增量。
	apply, err := c.readTail(ctx, intent)
	if err != nil || apply == nil {
		return intent, err
	}
	scope, instance, found, err := c.readInstance(ctx, intent)
	if err != nil {
		return intent, err
	}
	if !found {
		return intent, ErrResourceIdentity
	}
	// 删除前再次核对面板关系，将复核和提交标记放到同一事务。
	verifyAndApply := func(tx *gorm.DB) error {
		if err := c.panel.VerifyDrain(tx, intent); err != nil {
			return ErrPanelDrain
		}
		return apply(tx)
	}
	submitted, err := c.advancePanel(ctx, intent, registry.CleanupDeleteRequested, registry.CleanupProgress{}, verifyAndApply)
	if err != nil {
		return intent, err
	}
	if ctx.Err() != nil || c.now().UnixMilli() >= submitted.LeaseUntil {
		return submitted, ErrDeleteOutcomeUnknown
	}
	operationID, err := c.provider.DeleteInstance(ctx, scope, instance)
	if err != nil || !operationIDPattern.MatchString(operationID) {
		return submitted, ErrDeleteOutcomeUnknown
	}
	// 即使原调用已取消，也可在有效租约内短时保存已收到的回执。
	persistCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), persistenceTimeout)
	defer cancel()
	return c.advance(persistCtx, submitted, registry.CleanupDeleteRequested, registry.CleanupProgress{OperationID: operationID}, nil)
}

func (c *Coordinator) readTail(ctx context.Context, intent model.LightsailCleanupIntent) (func(*gorm.DB) error, error) {
	apply, err := c.panel.PrepareFinalTraffic(ctx, intent)
	if errors.Is(err, ErrTrafficActive) {
		return nil, nil
	}
	if err != nil || apply == nil {
		return nil, ErrPanelTraffic
	}
	return panelWrite(apply, ErrPanelTraffic), nil
}

func (c *Coordinator) readInstance(ctx context.Context, intent model.LightsailCleanupIntent) (Scope, CloudInstance, bool, error) {
	scope := Scope{AccountID: intent.AccountID, ProfileName: intent.ProfileName, Region: intent.Region}
	if !accountIDPattern.MatchString(scope.AccountID) || lightsail.ValidateProfileName(scope.ProfileName) != nil {
		return scope, CloudInstance{}, false, ErrAccountIdentity
	}
	if lightsail.ValidateRegion(scope.Region) != nil || intent.InstanceName == "" {
		return scope, CloudInstance{}, false, ErrResourceIdentity
	}
	account, err := c.provider.AccountID(ctx, scope.ProfileName)
	if err != nil || account != scope.AccountID {
		return scope, CloudInstance{}, false, ErrAccountIdentity
	}
	instance, found, err := c.provider.GetInstance(ctx, scope, intent.InstanceName)
	if err != nil {
		return scope, CloudInstance{}, false, ErrProviderRead
	}
	if !found {
		return scope, CloudInstance{}, false, nil
	}
	if !resourceIDPattern.MatchString(instance.ID) || instance.Name != intent.InstanceName ||
		(intent.CloudResourceID != "" && instance.ID != intent.CloudResourceID) ||
		instance.Tags[lightsail.ManagedByTag] != lightsail.ManagedByValue ||
		instance.Tags[lightsail.ProjectTag] != lightsail.ProjectValue ||
		instance.Tags[lightsail.AccountIDTag] != scope.AccountID ||
		instance.Tags[lightsail.ProfileNameTag] != scope.ProfileName {
		return scope, CloudInstance{}, false, ErrResourceIdentity
	}
	return scope, instance, true, nil
}

func (c *Coordinator) advance(ctx context.Context, intent model.LightsailCleanupIntent, next string, progress registry.CleanupProgress, apply func(*gorm.DB) error) (model.LightsailCleanupIntent, error) {
	updated, err := c.store.AdvanceCleanup(ctx, intent, next, progress, c.now(), apply)
	if err != nil {
		return intent, err
	}
	return updated, nil
}

func (c *Coordinator) advancePanel(ctx context.Context, intent model.LightsailCleanupIntent, next string, progress registry.CleanupProgress, apply func(*gorm.DB) error) (model.LightsailCleanupIntent, error) {
	// 面板写入与普通流量归集共用串行写入入口。队列只处理事务，不接触外部服务。
	updated := intent
	err := c.panel.SerializeMutation(func() error {
		var err error
		updated, err = c.advance(ctx, intent, next, progress, apply)
		return err
	})
	return updated, err
}

func panelWrite(apply func(*gorm.DB) error, failure error) func(*gorm.DB) error {
	return func(tx *gorm.DB) error {
		if err := apply(tx); err != nil {
			return failure
		}
		return nil
	}
}
