package scaleout

import (
	"context"
	"errors"
	"time"

	"gorm.io/gorm"
	"gorm.io/gorm/clause"
	"gorm.io/gorm/logger"

	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
)

const (
	StatusReserved   = "reserved"
	StatusSubmitting = "submitting"
	StatusWaiting    = "waiting"
	StatusAvailable  = "available"
	StatusFailed     = "failed"

	OperationPending   = "pending"
	OperationSucceeded = "succeeded"
	OperationFailed    = "failed"

	FailureCloudOperationFailed = "cloud_operation_failed"
)

var (
	ErrIntentConflict    = errors.New("Lightsail creation intent conflicts with a persisted request")
	ErrLeaseLost         = errors.New("Lightsail creation intent lease is no longer valid")
	ErrInvalidLease      = errors.New("Lightsail creation intent lease duration is invalid")
	ErrInvalidTransition = errors.New("Lightsail creation intent state transition is invalid")
	ErrInvalidLimit      = errors.New("Lightsail creation intent batch limit must be positive")
	ErrStoreUnavailable  = errors.New("Lightsail creation intent storage is unavailable")
)

var pendingStatuses = []string{StatusReserved, StatusSubmitting, StatusWaiting}

type Store struct{ db *gorm.DB }

type OperationProgress struct {
	ID    string
	State string
}

func NewStore(db *gorm.DB) *Store {
	if db == nil {
		return &Store{}
	}
	return &Store{db: db.Session(&gorm.Session{Logger: logger.Discard})}
}

func (s *Store) Reserve(ctx context.Context, request model.LightsailCreateIntent) (model.LightsailCreateIntent, error) {
	if s == nil || s.db == nil {
		return model.LightsailCreateIntent{}, ErrStoreUnavailable
	}
	intent := model.LightsailCreateIntent{
		PoolID: request.PoolID, AccountID: request.AccountID, ProfileName: request.ProfileName, Region: request.Region,
		IdempotencyKey: request.IdempotencyKey, InstanceName: request.InstanceName, AvailabilityZone: request.AvailabilityZone,
		BundleID: request.BundleID, BlueprintID: request.BlueprintID, Status: StatusReserved,
	}
	db := s.db.WithContext(ctx)
	result := db.Clauses(clause.OnConflict{DoNothing: true}).Create(&intent)
	if result.Error != nil {
		return model.LightsailCreateIntent{}, intentStoreError(result.Error)
	}
	if result.RowsAffected == 1 {
		return intent, nil
	}

	// 唯一键冲突后读取原请求，避免重试覆盖已提交的参数或状态。
	var persisted model.LightsailCreateIntent
	err := db.Where("pool_id = ? AND account_id = ? AND region = ? AND idempotency_key = ?",
		request.PoolID, request.AccountID, request.Region, request.IdempotencyKey).Take(&persisted).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return model.LightsailCreateIntent{}, ErrIntentConflict
	}
	if err != nil {
		return model.LightsailCreateIntent{}, intentStoreError(err)
	}
	if persisted.ProfileName != request.ProfileName || persisted.InstanceName != request.InstanceName ||
		persisted.AvailabilityZone != request.AvailabilityZone || persisted.BundleID != request.BundleID ||
		persisted.BlueprintID != request.BlueprintID {
		return model.LightsailCreateIntent{}, ErrIntentConflict
	}
	return persisted, nil
}

func (s *Store) Get(ctx context.Context, id int64) (model.LightsailCreateIntent, error) {
	var intent model.LightsailCreateIntent
	if s == nil || s.db == nil {
		return intent, ErrStoreUnavailable
	}
	err := s.db.WithContext(ctx).Where("id = ?", id).Take(&intent).Error
	return intent, intentStoreError(err)
}

func (s *Store) ListPending(ctx context.Context, limit int) ([]model.LightsailCreateIntent, error) {
	if s == nil || s.db == nil {
		return nil, ErrStoreUnavailable
	}
	if limit <= 0 {
		return nil, ErrInvalidLimit
	}
	// 优先检查领取次数较少的意图，以便暂时不可见的实例释放处理机会。
	var intents []model.LightsailCreateIntent
	err := s.db.WithContext(ctx).Where("status IN ?", pendingStatuses).
		Order("lease_generation ASC, id ASC").Limit(limit).Find(&intents).Error
	return intents, intentStoreError(err)
}

func (s *Store) Claim(ctx context.Context, id int64, now time.Time, ttl time.Duration) (model.LightsailCreateIntent, bool, error) {
	var intent model.LightsailCreateIntent
	if s == nil || s.db == nil {
		return intent, false, ErrStoreUnavailable
	}
	started := now.UnixMilli()
	until := now.Add(ttl).UnixMilli()
	if until <= started || until == 0 {
		return intent, false, ErrInvalidLease
	}

	// 同一条语句领取并返回租约，在并发和进程接管时保留准确的代次。
	result := s.db.WithContext(ctx).Model(&intent).Clauses(clause.Returning{}).
		Where("id = ? AND status IN ?", id, pendingStatuses).
		Where("lease_until = 0 OR lease_until <= ?", started).
		Where("lease_generation = 0 OR lease_started_at <= ?", started).
		UpdateColumns(map[string]any{
			"lease_generation": gorm.Expr("lease_generation + 1"),
			"lease_started_at": started,
			"lease_until":      until,
		})
	if result.Error != nil {
		return model.LightsailCreateIntent{}, false, intentStoreError(result.Error)
	}
	return intent, result.RowsAffected == 1, nil
}

func (s *Store) Advance(ctx context.Context, current model.LightsailCreateIntent, status string, operation OperationProgress, failureCode string, now time.Time) (model.LightsailCreateIntent, error) {
	var intent model.LightsailCreateIntent
	if s == nil || s.db == nil {
		return intent, ErrStoreUnavailable
	}
	previous := OperationProgress{ID: current.OperationID, State: current.OperationState}
	if operation == (OperationProgress{}) {
		operation = previous
	}
	if !validTransition(current.Status, status) || !validOperationTransition(previous, operation) ||
		!validOutcome(status, failureCode, operation.State) || (status == StatusSubmitting && operation.ID != "") {
		return intent, ErrInvalidTransition
	}

	timestamp := now.UnixMilli()
	// 旧工作进程即使收到迟到的云响应，也不能改写已过期或已接管的意图。
	result := s.db.WithContext(ctx).Model(&intent).Clauses(clause.Returning{}).
		Where("id = ? AND status = ?", current.ID, current.Status).
		Where("operation_id = ? AND operation_state = ?", previous.ID, previous.State).
		Where("lease_generation = ? AND lease_generation > 0", current.LeaseGeneration).
		Where("lease_started_at <= ? AND lease_until > ? AND lease_until <> 0", timestamp, timestamp).
		UpdateColumns(map[string]any{
			"status":          status,
			"operation_id":    operation.ID,
			"operation_state": operation.State,
			"failure_code":    failureCode,
			"updated_at":      timestamp,
		})
	if result.Error != nil {
		return model.LightsailCreateIntent{}, intentStoreError(result.Error)
	}
	if result.RowsAffected != 1 {
		return model.LightsailCreateIntent{}, ErrLeaseLost
	}
	return intent, nil
}

func (s *Store) Release(ctx context.Context, id, generation int64) error {
	if s == nil || s.db == nil {
		return ErrStoreUnavailable
	}
	err := s.db.WithContext(ctx).Model(&model.LightsailCreateIntent{}).
		Where("id = ? AND lease_generation = ? AND lease_until <> 0", id, generation).
		UpdateColumn("lease_until", 0).Error
	return intentStoreError(err)
}

func validTransition(from, to string) bool {
	switch from {
	case StatusReserved:
		return to == StatusSubmitting
	case StatusSubmitting, StatusWaiting:
		return to == StatusWaiting || to == StatusAvailable || to == StatusFailed
	default:
		return false
	}
}

func validOperationTransition(previous, next OperationProgress) bool {
	if next == (OperationProgress{}) {
		return previous == (OperationProgress{})
	}
	if next.ID == "" || (previous.ID != "" && previous.ID != next.ID) {
		return false
	}
	switch next.State {
	case OperationPending, OperationSucceeded, OperationFailed:
		return previous.State == "" || previous.State == OperationPending || previous.State == next.State
	default:
		return false
	}
}

func validOutcome(status, code, operationState string) bool {
	switch status {
	case StatusFailed:
		return code == FailureCloudOperationFailed && operationState == OperationFailed
	case StatusAvailable:
		return code == "" && operationState != OperationPending
	default:
		return code == ""
	}
}

func intentStoreError(err error) error {
	switch {
	case err == nil:
		return nil
	case errors.Is(err, gorm.ErrRecordNotFound):
		return gorm.ErrRecordNotFound
	case errors.Is(err, context.Canceled):
		return context.Canceled
	case errors.Is(err, context.DeadlineExceeded):
		return context.DeadlineExceeded
	default:
		return ErrStoreUnavailable
	}
}
