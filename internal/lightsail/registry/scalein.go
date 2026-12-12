package registry

import (
	"context"
	"errors"
	"regexp"
	"time"

	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
	"gorm.io/gorm/logger"
)

var (
	ErrCleanupStoreUnavailable = errors.New("Lightsail cleanup storage is unavailable")
	ErrCleanupLeaseLost        = errors.New("Lightsail cleanup lease is no longer valid")
	ErrCleanupTransition       = errors.New("Lightsail cleanup phase transition is invalid")

	cleanupIdentityPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:/+=-]{0,255}$`)
	pausedCleanupPhases    = []string{CleanupDrained, CleanupTrafficCollected, CleanupDeleteRequested, CleanupInstanceDeleted, CleanupPanelCleaned, CleanupComplete}
)

type CleanupProgress struct {
	ResourceID  string
	OperationID string
	DrainUntil  int64
}

func (s *Store) GetCleanup(ctx context.Context, id int) (model.LightsailCleanupIntent, error) {
	var intent model.LightsailCleanupIntent
	if s == nil || s.db == nil {
		return intent, ErrCleanupStoreUnavailable
	}
	err := s.cleanupSession(ctx).Where("id = ?", id).Take(&intent).Error
	return intent, cleanupStoreError(err)
}

func (s *Store) PendingCleanup(ctx context.Context, limit int) ([]model.LightsailCleanupIntent, error) {
	if s == nil || s.db == nil {
		return nil, ErrCleanupStoreUnavailable
	}
	if limit < 1 || limit > 500 {
		return nil, errors.New("Lightsail cleanup query limit is invalid")
	}
	// 先处理领取次数较少的意图，避免等待云端确认的旧任务长期占据批量查询。
	var intents []model.LightsailCleanupIntent
	err := actionableCleanups(s.cleanupSession(ctx)).
		Order("lease_generation ASC, id ASC").Limit(limit).Find(&intents).Error
	return intents, cleanupStoreError(err)
}

func (s *Store) ClaimCleanup(ctx context.Context, id int, now time.Time, ttl time.Duration) (model.LightsailCleanupIntent, bool, error) {
	var intent model.LightsailCleanupIntent
	if s == nil || s.db == nil {
		return intent, false, ErrCleanupStoreUnavailable
	}
	started, until := now.UnixMilli(), now.Add(ttl).UnixMilli()
	if started < 0 || until <= started {
		return intent, false, errors.New("Lightsail cleanup lease interval is invalid")
	}

	result := actionableCleanups(s.cleanupSession(ctx).Model(&intent)).
		Clauses(clause.Returning{}).
		Where("id = ?", id).
		Where("lease_until = 0 OR lease_until <= ?", started).
		Where("lease_generation = 0 OR lease_started_at <= ?", started).
		UpdateColumns(map[string]any{
			"lease_generation": gorm.Expr("lease_generation + 1"),
			"lease_started_at": started,
			"lease_until":      until,
		})
	if result.Error != nil {
		return model.LightsailCleanupIntent{}, false, cleanupStoreError(result.Error)
	}
	return intent, result.RowsAffected == 1, nil
}

// AdvanceCleanup 在同一事务内提交面板更改和新的缩容阶段，避免两者在重启后失配。
func (s *Store) AdvanceCleanup(ctx context.Context, current model.LightsailCleanupIntent, next string, progress CleanupProgress, now time.Time, apply func(*gorm.DB) error) (model.LightsailCleanupIntent, error) {
	var updated model.LightsailCleanupIntent
	if s == nil || s.db == nil {
		return updated, ErrCleanupStoreUnavailable
	}
	timestamp := now.UnixMilli()
	if !validCleanupTransition(current, next, progress, timestamp, apply != nil) {
		return updated, ErrCleanupTransition
	}
	columns := map[string]any{"phase": next, "updated_at": timestamp}
	if progress.ResourceID != "" {
		columns["cloud_resource_id"] = progress.ResourceID
		columns["drain_until"] = progress.DrainUntil
	}
	if progress.OperationID != "" {
		columns["delete_operation_id"] = progress.OperationID
	}

	var applyErr error
	err := s.cleanupSession(ctx).Transaction(func(tx *gorm.DB) error {
		// 在运行面板事务回调前用租约代次和完整阶段回执验证执行权。
		result := tx.Model(&updated).Clauses(clause.Returning{}).
			Where("id = ? AND managed_node_id = ? AND node_id = ? AND phase = ?", current.Id, current.ManagedNodeID, current.NodeID, current.Phase).
			Where("cloud_resource_id = ? AND delete_operation_id = ? AND drain_until = ?", current.CloudResourceID, current.DeleteOperationID, current.DrainUntil).
			Where("lease_generation = ? AND lease_generation > 0", current.LeaseGeneration).
			Where("lease_started_at <= ? AND lease_until > ?", timestamp, timestamp).
			UpdateColumns(columns)
		if result.Error != nil {
			return result.Error
		}
		if result.RowsAffected != 1 {
			return ErrCleanupLeaseLost
		}
		if apply != nil {
			applyErr = apply(tx)
			if applyErr != nil {
				return applyErr
			}
		}
		if next == CleanupComplete {
			result := tx.Model(&model.LightsailManagedNode{}).
				Where("id = ? AND node_id = ? AND state = ?", updated.ManagedNodeID, updated.NodeID, ManagedNodeCleanup).
				Where("account_id = ? AND profile_name = ? AND region = ? AND instance_name = ?", updated.AccountID, updated.ProfileName, updated.Region, updated.InstanceName).
				Update("state", ManagedNodeDeleted)
			if result.Error != nil {
				return result.Error
			}
			if result.RowsAffected != 1 {
				return ErrCleanupTransition
			}
		}
		return nil
	})
	if applyErr != nil {
		return model.LightsailCleanupIntent{}, applyErr
	}
	if err != nil {
		return model.LightsailCleanupIntent{}, cleanupStoreError(err)
	}
	return updated, nil
}

func (s *Store) ReleaseCleanup(ctx context.Context, id int, generation int64) error {
	if s == nil || s.db == nil {
		return ErrCleanupStoreUnavailable
	}
	err := s.cleanupSession(ctx).Model(&model.LightsailCleanupIntent{}).
		Where("id = ? AND lease_generation = ? AND lease_until <> 0", id, generation).
		UpdateColumn("lease_until", 0).Error
	return cleanupStoreError(err)
}

// CleanupTrafficPaused 在摘流事务提交后，阻止常规采集覆盖尾流量归集和清理。
func CleanupTrafficPaused(db *gorm.DB, nodeID int) (bool, error) {
	var intent model.LightsailCleanupIntent
	err := trafficPausedCleanups(db).Select("id").Where("node_id = ?", nodeID).Take(&intent).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return false, nil
	}
	return err == nil, cleanupStoreError(err)
}

// PausedCleanupTrafficNodes 一次读取常规采集应跳过的节点。
func PausedCleanupTrafficNodes(db *gorm.DB) (map[int]struct{}, error) {
	var ids []int
	if err := trafficPausedCleanups(db).Distinct("node_id").Pluck("node_id", &ids).Error; err != nil {
		return nil, cleanupStoreError(err)
	}
	paused := make(map[int]struct{}, len(ids))
	for _, id := range ids {
		paused[id] = struct{}{}
	}
	return paused, nil
}

func trafficPausedCleanups(db *gorm.DB) *gorm.DB {
	return db.Model(&model.LightsailCleanupIntent{}).Where("phase IN ? AND cloud_resource_id <> ''", pausedCleanupPhases)
}

func (s *Store) cleanupSession(ctx context.Context) *gorm.DB {
	return s.db.Session(&gorm.Session{Logger: logger.Discard}).WithContext(ctx)
}

func actionableCleanups(db *gorm.DB) *gorm.DB {
	// 旧版已越过 prepared 的记录没有云端身份，不能按新的流程清理。
	return db.Where("(phase = ? OR (phase IN ? AND phase <> ? AND cloud_resource_id <> '' AND drain_until > 0))",
		CleanupPrepared, pausedCleanupPhases, CleanupComplete)
}

func validCleanupTransition(current model.LightsailCleanupIntent, next string, progress CleanupProgress, timestamp int64, hasApply bool) bool {
	if current.Phase == CleanupPrepared {
		return next == CleanupDrained && current.CloudResourceID == "" && current.DrainUntil == 0 &&
			current.DeleteOperationID == "" && cleanupIdentityPattern.MatchString(progress.ResourceID) &&
			progress.DrainUntil > 0 && progress.DrainUntil >= timestamp && progress.OperationID == "" && hasApply
	}
	if current.CloudResourceID == "" || current.DrainUntil <= 0 {
		return false
	}
	if current.Phase == CleanupDeleteRequested && next == CleanupDeleteRequested {
		return progress.ResourceID == "" && progress.DrainUntil == 0 && cleanupIdentityPattern.MatchString(progress.OperationID) &&
			(current.DeleteOperationID == "" || current.DeleteOperationID == progress.OperationID) && !hasApply
	}
	if progress != (CleanupProgress{}) {
		return false
	}
	switch current.Phase {
	case CleanupDrained:
		return next == CleanupTrafficCollected && timestamp >= current.DrainUntil && hasApply
	case CleanupTrafficCollected:
		return next == CleanupDeleteRequested && hasApply
	case CleanupDeleteRequested:
		return next == CleanupInstanceDeleted && !hasApply
	case CleanupInstanceDeleted:
		return next == CleanupPanelCleaned && hasApply
	case CleanupPanelCleaned:
		return next == CleanupComplete && !hasApply
	default:
		return false
	}
}

func cleanupStoreError(err error) error {
	switch {
	case err == nil:
		return nil
	case errors.Is(err, gorm.ErrRecordNotFound):
		return gorm.ErrRecordNotFound
	case errors.Is(err, context.Canceled):
		return context.Canceled
	case errors.Is(err, context.DeadlineExceeded):
		return context.DeadlineExceeded
	case errors.Is(err, ErrCleanupLeaseLost):
		return ErrCleanupLeaseLost
	case errors.Is(err, ErrCleanupTransition):
		return ErrCleanupTransition
	default:
		return ErrCleanupStoreUnavailable
	}
}
