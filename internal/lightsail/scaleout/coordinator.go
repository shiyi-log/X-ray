package scaleout

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail"
)

const (
	PoolIDTag       = "xray-pool-id"
	CreateIntentTag = "xray-create-intent"

	leaseDuration      = 45 * time.Second
	providerTimeout    = 30 * time.Second
	persistenceTimeout = 5 * time.Second
)

var (
	ErrInvalidRequest       = errors.New("Lightsail create settings are invalid")
	ErrProviderUnavailable  = errors.New("Lightsail provider is unavailable")
	ErrAccountIdentity      = errors.New("Lightsail account identity could not be verified")
	ErrCreateOutcomeUnknown = errors.New("Lightsail create outcome is unknown")
	ErrProviderRead         = errors.New("Lightsail create progress could not be read")
	ErrResourceIdentity     = errors.New("Lightsail create resource could not be verified")

	identifierPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`)
	accountIDPattern  = regexp.MustCompile(`^[0-9]{12}$`)
)

type Request struct {
	PoolID           string
	AccountID        string
	ProfileName      string
	Region           string
	IdempotencyKey   string
	AvailabilityZone string
	BundleID         string
	BlueprintID      string
}

type Scope struct {
	PoolID      string
	AccountID   string
	ProfileName string
	Region      string
}

type CreateRequest struct {
	Scope
	InstanceName     string
	AvailabilityZone string
	BundleID         string
	BlueprintID      string
	Tags             map[string]string
}

type CloudOperation struct {
	ID           string
	InstanceName string
	State        string
}

type CloudInstance struct {
	Name  string
	State string
	Tags  map[string]string
}

// Provider 按指定账户配置和地区访问云资源，确认资源缺失后才返回 false 和 nil。
// 操作状态使用 OperationPending、OperationSucceeded 或 OperationFailed。
// Provider 应遵守上下文时限，CreateInstance 不能在结果不明时自行重试。
type Provider interface {
	AccountID(ctx context.Context, profileName string) (string, error)
	CreateInstance(ctx context.Context, request CreateRequest) (CloudOperation, error)
	GetInstance(ctx context.Context, scope Scope, name string) (CloudInstance, bool, error)
	GetOperation(ctx context.Context, scope Scope, id string) (CloudOperation, bool, error)
}

type Coordinator struct {
	store    *Store
	provider Provider
	now      func() time.Time
}

func New(store *Store, provider Provider, now func() time.Time) *Coordinator {
	if now == nil {
		now = time.Now
	}
	return &Coordinator{store: store, provider: provider, now: now}
}

// Reserve 固定实例名和创建参数，调用时只操作本地数据库。
func (c *Coordinator) Reserve(ctx context.Context, request Request) (model.LightsailCreateIntent, error) {
	intent := model.LightsailCreateIntent{
		PoolID:           strings.TrimSpace(request.PoolID),
		AccountID:        strings.TrimSpace(request.AccountID),
		ProfileName:      strings.TrimSpace(request.ProfileName),
		Region:           strings.TrimSpace(request.Region),
		IdempotencyKey:   strings.TrimSpace(request.IdempotencyKey),
		AvailabilityZone: strings.TrimSpace(request.AvailabilityZone),
		BundleID:         strings.TrimSpace(request.BundleID),
		BlueprintID:      strings.TrimSpace(request.BlueprintID),
		Status:           StatusReserved,
	}
	zoneSuffix, matchesRegion := strings.CutPrefix(intent.AvailabilityZone, intent.Region)
	if !identifierPattern.MatchString(intent.PoolID) || !identifierPattern.MatchString(intent.IdempotencyKey) ||
		!accountIDPattern.MatchString(intent.AccountID) || lightsail.ValidateProfileName(intent.ProfileName) != nil ||
		len(intent.Region) > 32 || lightsail.ValidateRegion(intent.Region) != nil ||
		!matchesRegion || len(zoneSuffix) != 1 || zoneSuffix[0] < 'a' || zoneSuffix[0] > 'f' ||
		!identifierPattern.MatchString(intent.BundleID) || !identifierPattern.MatchString(intent.BlueprintID) {
		return model.LightsailCreateIntent{}, ErrInvalidRequest
	}
	// 同一账号、地区、节点池和幂等键始终对应相同的云实例名。配置名称的冲突由存储层拒绝。
	key := strings.Join([]string{intent.PoolID, intent.AccountID, intent.Region, intent.IdempotencyKey}, "\x00")
	digest := sha256.Sum256([]byte(key))
	intent.InstanceName = "xray-" + hex.EncodeToString(digest[:16])
	return c.store.Reserve(ctx, intent)
}

// Step 在租约内提交或读取一个创建意图。已提交的意图只能通过云端读操作恢复。
func (c *Coordinator) Step(ctx context.Context, id int64) (intent model.LightsailCreateIntent, err error) {
	if c.provider == nil {
		return model.LightsailCreateIntent{}, ErrProviderUnavailable
	}
	workCtx, cancel := context.WithTimeout(ctx, providerTimeout)
	defer cancel()
	intent, claimed, err := c.store.Claim(workCtx, id, c.now(), leaseDuration)
	if err != nil {
		return intent, err
	}
	if !claimed {
		return c.store.Get(workCtx, id)
	}
	generation := intent.LeaseGeneration
	defer func() {
		releaseCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), persistenceTimeout)
		defer cancel()
		if releaseErr := c.store.Release(releaseCtx, id, generation); releaseErr != nil {
			err = errors.Join(err, releaseErr)
		}
	}()

	scope := Scope{PoolID: intent.PoolID, AccountID: intent.AccountID, ProfileName: intent.ProfileName, Region: intent.Region}
	actualAccountID, err := c.provider.AccountID(workCtx, scope.ProfileName)
	if err != nil || !accountIDPattern.MatchString(actualAccountID) || actualAccountID != scope.AccountID {
		return intent, ErrAccountIdentity
	}
	if intent.Status == StatusReserved {
		return c.submit(workCtx, intent, scope)
	}
	return c.reconcile(workCtx, intent, scope)
}

// Resume 处理一次限定数量的待恢复意图，每个意图独立推进。
func (c *Coordinator) Resume(ctx context.Context, limit int) error {
	pending, err := c.store.ListPending(ctx, limit)
	if err != nil {
		return err
	}
	var failures []error
	for _, intent := range pending {
		if err := ctx.Err(); err != nil {
			failures = append(failures, err)
			break
		}
		if _, err := c.Step(ctx, intent.ID); err != nil {
			failures = append(failures, fmt.Errorf("Lightsail create intent %d: %w", intent.ID, err))
		}
	}
	return errors.Join(failures...)
}

func (c *Coordinator) submit(ctx context.Context, intent model.LightsailCreateIntent, scope Scope) (model.LightsailCreateIntent, error) {
	// 先写入提交标记。崩溃或超时后，后续执行者从同一名称查证云端接单情况。
	claimed, err := c.store.Advance(ctx, intent, StatusSubmitting, OperationProgress{}, "", c.now())
	if err != nil {
		return intent, err
	}
	if ctx.Err() != nil {
		return claimed, ErrCreateOutcomeUnknown
	}
	operation, err := c.provider.CreateInstance(ctx, CreateRequest{
		Scope:            scope,
		InstanceName:     claimed.InstanceName,
		AvailabilityZone: claimed.AvailabilityZone,
		BundleID:         claimed.BundleID,
		BlueprintID:      claimed.BlueprintID,
		Tags:             ownershipTags(claimed),
	})
	if err != nil || !operation.matchesInstance(claimed.InstanceName) {
		return claimed, ErrCreateOutcomeUnknown
	}
	return c.recordObservation(ctx, claimed, StatusWaiting, OperationProgress{ID: operation.ID, State: operation.State}, "")
}

func (c *Coordinator) reconcile(ctx context.Context, intent model.LightsailCreateIntent, scope Scope) (model.LightsailCreateIntent, error) {
	savedOperation := OperationProgress{ID: intent.OperationID, State: intent.OperationState}
	operation, err := c.readOperation(ctx, scope, intent.InstanceName, savedOperation)
	if err != nil {
		return intent, err
	}
	status, instanceErr := c.readInstanceStatus(ctx, scope, intent, operation)
	if operation == savedOperation {
		if status == intent.Status {
			return intent, instanceErr
		}
		operation = OperationProgress{}
	}
	failureCode := ""
	if status == StatusFailed {
		failureCode = FailureCloudOperationFailed
	}
	updated, err := c.recordObservation(ctx, intent, status, operation, failureCode)
	if err != nil {
		return updated, errors.Join(instanceErr, err)
	}
	return updated, instanceErr
}

func (c *Coordinator) readOperation(ctx context.Context, scope Scope, instanceName string, saved OperationProgress) (OperationProgress, error) {
	if saved.ID == "" {
		return saved, nil
	}
	if !identifierPattern.MatchString(saved.ID) {
		return saved, ErrResourceIdentity
	}
	operation, found, err := c.provider.GetOperation(ctx, scope, saved.ID)
	if err != nil {
		return saved, ErrProviderRead
	}
	if !found {
		return saved, nil
	}
	if operation.ID != saved.ID || !operation.matchesInstance(instanceName) {
		return saved, ErrResourceIdentity
	}
	if saved.State == OperationSucceeded || saved.State == OperationFailed {
		// 保留已确认的终态，忽略回退到 pending 的读结果，拒绝互相矛盾的终态。
		if operation.State == OperationPending {
			return saved, nil
		}
		if operation.State != saved.State {
			return saved, ErrResourceIdentity
		}
	}
	return OperationProgress{ID: operation.ID, State: operation.State}, nil
}

func (c *Coordinator) readInstanceStatus(ctx context.Context, scope Scope, intent model.LightsailCreateIntent, operation OperationProgress) (string, error) {
	instance, found, err := c.provider.GetInstance(ctx, scope, intent.InstanceName)
	if err != nil {
		return intent.Status, ErrProviderRead
	}
	if !found {
		if operation.State == OperationFailed {
			return StatusFailed, nil
		}
		return intent.Status, nil
	}
	if instance.Name != intent.InstanceName || !containsOwnershipTags(instance.Tags, ownershipTags(intent)) {
		return intent.Status, ErrResourceIdentity
	}
	// 已知操作需读到终态。提交响应丢失而无操作 ID 时，可凭已核实的运行实例恢复。
	if instance.State == "running" && (operation.ID == "" || operation.State == OperationSucceeded || operation.State == OperationFailed) {
		return StatusAvailable, nil
	}
	// 已确认资源存在，继续等待实例状态收敛，即使云操作报告失败。
	return intent.Status, nil
}

func (c *Coordinator) recordObservation(ctx context.Context, intent model.LightsailCreateIntent, status string, operation OperationProgress, failureCode string) (model.LightsailCreateIntent, error) {
	// 已观察到的云端结果可短暂脱离父上下文回写，回写仍受租约约束。
	persistCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), persistenceTimeout)
	defer cancel()
	updated, err := c.store.Advance(persistCtx, intent, status, operation, failureCode, c.now())
	if err != nil {
		return intent, err
	}
	return updated, nil
}

func (operation CloudOperation) matchesInstance(instanceName string) bool {
	return identifierPattern.MatchString(operation.ID) && operation.InstanceName == instanceName &&
		(operation.State == OperationPending || operation.State == OperationSucceeded || operation.State == OperationFailed)
}

func ownershipTags(intent model.LightsailCreateIntent) map[string]string {
	return map[string]string{
		lightsail.ManagedByTag:   lightsail.ManagedByValue,
		lightsail.ProjectTag:     lightsail.ProjectValue,
		lightsail.AccountIDTag:   intent.AccountID,
		lightsail.ProfileNameTag: intent.ProfileName,
		PoolIDTag:                intent.PoolID,
		CreateIntentTag:          intent.InstanceName,
	}
}

func containsOwnershipTags(actual, expected map[string]string) bool {
	for key, value := range expected {
		if actual[key] != value {
			return false
		}
	}
	return true
}
