package scaleout

import (
	"errors"
	"fmt"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"

	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
)

func openIntentStore(t *testing.T, path string) *Store {
	t.Helper()
	db, err := gorm.Open(sqlite.Open(path+"?_journal_mode=WAL&_busy_timeout=10000"), &gorm.Config{Logger: logger.Discard})
	if err != nil {
		t.Fatal(err)
	}
	sqlDB, err := db.DB()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = sqlDB.Close() })
	if err := db.AutoMigrate(&model.LightsailCreateIntent{}); err != nil {
		t.Fatal(err)
	}
	return NewStore(db)
}

func storeIntentFixture() model.LightsailCreateIntent {
	return model.LightsailCreateIntent{
		PoolID: "fixture-pool", AccountID: "123456789012", ProfileName: "fixture-profile", Region: "us-east-1",
		IdempotencyKey: "fixture-create-1", InstanceName: "xui-fixture-1", AvailabilityZone: "us-east-1a",
		BundleID: "nano_3_0", BlueprintID: "debian_12",
	}
}

func TestStoreDeduplicatesConcurrentReservationAndClaim(t *testing.T) {
	path := filepath.Join(t.TempDir(), "create-intents.db")
	stores := []*Store{openIntentStore(t, path), openIntentStore(t, path)}
	request := storeIntentFixture()
	now := time.Now().Truncate(time.Millisecond)
	start := make(chan struct{})
	type outcome struct {
		id      int64
		claimed bool
		err     error
	}
	results := make(chan outcome, 12)
	var workers sync.WaitGroup
	for i := 0; i < cap(results); i++ {
		store := stores[i%len(stores)]
		workers.Go(func() {
			<-start
			intent, err := store.Reserve(t.Context(), request)
			if err != nil {
				results <- outcome{err: fmt.Errorf("reserve: %w", err)}
				return
			}
			_, claimed, err := store.Claim(t.Context(), intent.ID, now, time.Second)
			results <- outcome{id: intent.ID, claimed: claimed, err: err}
		})
	}
	close(start)
	workers.Wait()
	close(results)
	var id int64
	claims := 0
	for result := range results {
		if result.err != nil || result.id == 0 {
			t.Fatalf("concurrent reservation and claim: %+v", result)
		}
		if id != 0 && result.id != id {
			t.Fatalf("one request has multiple intents: %d and %d", result.id, id)
		}
		id = result.id
		if result.claimed {
			claims++
		}
	}
	if claims != 1 {
		t.Fatalf("successful claims = %d, want 1", claims)
	}
	rows, err := stores[0].ListPending(t.Context(), 10)
	if err != nil || len(rows) != 1 || rows[0].ID != id || rows[0].LeaseGeneration != 1 {
		t.Fatalf("persisted intents = %+v, %v", rows, err)
	}
}

func TestStoreRejectsReservationChangesWithinScope(t *testing.T) {
	store := openIntentStore(t, filepath.Join(t.TempDir(), "create-intents.db"))
	ctx := t.Context()
	request := storeIntentFixture()
	first, err := store.Reserve(ctx, request)
	if err != nil || first.Status != StatusReserved {
		t.Fatalf("reserve = %+v, %v", first, err)
	}
	for name, change := range map[string]func(*model.LightsailCreateIntent){
		"profile":   func(intent *model.LightsailCreateIntent) { intent.ProfileName = "changed-profile" },
		"name":      func(intent *model.LightsailCreateIntent) { intent.InstanceName = "changed-name" },
		"zone":      func(intent *model.LightsailCreateIntent) { intent.AvailabilityZone = "us-east-1b" },
		"bundle":    func(intent *model.LightsailCreateIntent) { intent.BundleID = "changed-bundle" },
		"blueprint": func(intent *model.LightsailCreateIntent) { intent.BlueprintID = "changed-blueprint" },
	} {
		t.Run(name, func(t *testing.T) {
			changed := request
			change(&changed)
			if _, err := store.Reserve(t.Context(), changed); !errors.Is(err, ErrIntentConflict) {
				t.Fatalf("changing immutable %s = %v, want conflict", name, err)
			}
		})
	}
	changed := request
	changed.PoolID = "different-pool"
	if _, err := store.Reserve(ctx, changed); !errors.Is(err, ErrIntentConflict) {
		t.Fatalf("same instance name in another pool = %v, want conflict", err)
	}
	changed.InstanceName = "xui-different-pool-1"
	second, err := store.Reserve(ctx, changed)
	if err != nil || second.ID == first.ID {
		t.Fatalf("same key in another pool = %+v, %v", second, err)
	}
	if after, err := store.Get(ctx, first.ID); err != nil || after != first {
		t.Fatalf("original intent changed: %+v, %v", after, err)
	}
}

func TestStoreFencesStaleExpiredAndBackdatedLeaseWrites(t *testing.T) {
	path := filepath.Join(t.TempDir(), "create-intents.db")
	store := openIntentStore(t, path)
	restarted := openIntentStore(t, path)
	ctx := t.Context()
	intent, err := store.Reserve(ctx, storeIntentFixture())
	if err != nil {
		t.Fatal(err)
	}
	now := time.Date(2026, 12, 10, 12, 0, 0, 0, time.FixedZone("UTC+08", 8*60*60))
	initial, claimed, err := store.Claim(ctx, intent.ID, now, time.Second)
	if err != nil || !claimed || initial.LeaseGeneration != 1 || initial.LeaseUntil != now.Add(time.Second).UnixMilli() {
		t.Fatalf("first claim = %+v, %v, %v", initial, claimed, err)
	}
	if _, err := store.Advance(ctx, initial, StatusSubmitting, OperationProgress{}, "", now.Add(-time.Millisecond)); !errors.Is(err, ErrLeaseLost) {
		t.Fatalf("advance before acquisition = %v, want lost lease", err)
	}
	if _, err := store.Advance(ctx, initial, StatusAvailable, OperationProgress{}, "", now); !errors.Is(err, ErrInvalidTransition) {
		t.Fatalf("advance skipping submission = %v, want invalid transition", err)
	}
	submitting, err := store.Advance(ctx, initial, StatusSubmitting, OperationProgress{}, "", now)
	if err != nil || submitting.Status != StatusSubmitting {
		t.Fatalf("advance at acquisition = %+v, %v", submitting, err)
	}
	if _, claimed, err := restarted.Claim(ctx, intent.ID, now.Add(time.Second-time.Millisecond), time.Second); err != nil || claimed {
		t.Fatalf("claim before expiry = %v, %v", claimed, err)
	}
	expiry := now.Add(time.Second)
	if _, err := store.Advance(ctx, submitting, StatusAvailable, OperationProgress{}, "", expiry); !errors.Is(err, ErrLeaseLost) {
		t.Fatalf("advance at expiry = %v, want lost lease", err)
	}
	resumed, claimed, err := restarted.Claim(ctx, intent.ID, expiry, time.Second)
	if err != nil || !claimed || resumed.LeaseGeneration != 2 || resumed.Status != StatusSubmitting {
		t.Fatalf("claim at expiry = %+v, %v, %v", resumed, claimed, err)
	}
	if err := store.Release(ctx, submitting.ID, submitting.LeaseGeneration); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Advance(ctx, submitting, StatusWaiting, OperationProgress{ID: "old-operation", State: OperationPending}, "", now); !errors.Is(err, ErrLeaseLost) {
		t.Fatalf("advance with older generation = %v, want lost lease", err)
	}
	waiting, err := restarted.Advance(ctx, resumed, StatusWaiting, OperationProgress{ID: "persisted-operation", State: OperationPending}, "", expiry)
	if err != nil || waiting.Status != StatusWaiting || waiting.OperationID != "persisted-operation" {
		t.Fatalf("persist operation = %+v, %v", waiting, err)
	}
	if err := restarted.Release(ctx, waiting.ID, waiting.LeaseGeneration); err != nil {
		t.Fatal(err)
	}
	if _, claimed, err := store.Claim(ctx, intent.ID, now, time.Second); err != nil || claimed {
		t.Fatalf("claim using backdated clock = %v, %v", claimed, err)
	}
	resumed, claimed, err = store.Claim(ctx, intent.ID, expiry, time.Second)
	if err != nil || !claimed || resumed.LeaseGeneration != 3 || resumed.OperationID != "persisted-operation" {
		t.Fatalf("claim again = %+v, %v, %v", resumed, claimed, err)
	}
	available, err := store.Advance(ctx, resumed, StatusAvailable, OperationProgress{ID: resumed.OperationID, State: OperationSucceeded}, "", expiry)
	if err != nil || available.Status != StatusAvailable || available.OperationID != "persisted-operation" {
		t.Fatalf("terminal state = %+v, %v", available, err)
	}
	if _, claimed, err := restarted.Claim(ctx, intent.ID, expiry.Add(time.Second), time.Second); err != nil || claimed {
		t.Fatalf("claim terminal intent = %v, %v", claimed, err)
	}
	if rows, err := store.ListPending(ctx, 10); err != nil || len(rows) != 0 {
		t.Fatalf("pending includes terminal intent: %+v, %v", rows, err)
	}
}

func TestStorePersistsOperationStatesWithoutRegression(t *testing.T) {
	for _, tc := range []struct {
		state, intentStatus, failure string
	}{
		{OperationSucceeded, StatusAvailable, ""},
		{OperationFailed, StatusFailed, FailureCloudOperationFailed},
	} {
		t.Run(tc.state, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "create-intents.db")
			store := openIntentStore(t, path)
			ctx := t.Context()
			request := storeIntentFixture()
			intent, err := store.Reserve(ctx, request)
			if err != nil {
				t.Fatal(err)
			}
			now := time.Now()
			claimed, ok, err := store.Claim(ctx, intent.ID, now, time.Second)
			if err != nil || !ok {
				t.Fatalf("claim = %t, %v", ok, err)
			}
			submitting, err := store.Advance(ctx, claimed, StatusSubmitting, OperationProgress{}, "", now)
			if err != nil {
				t.Fatal(err)
			}
			pending := OperationProgress{ID: "persisted-operation", State: OperationPending}
			waiting, err := store.Advance(ctx, submitting, StatusWaiting, pending, "", now)
			if err != nil || waiting.OperationState != OperationPending {
				t.Fatalf("pending operation = %+v, %v", waiting, err)
			}
			if _, err := store.Advance(ctx, waiting, StatusFailed, OperationProgress{}, FailureCloudOperationFailed, now); !errors.Is(err, ErrInvalidTransition) {
				t.Fatalf("intent failed with pending operation = %v", err)
			}
			if _, err := store.Advance(ctx, waiting, StatusAvailable, OperationProgress{}, "", now); !errors.Is(err, ErrInvalidTransition) {
				t.Fatalf("intent available with pending operation = %v", err)
			}
			terminal := OperationProgress{ID: pending.ID, State: tc.state}
			progressed, err := store.Advance(ctx, waiting, StatusWaiting, terminal, "", now)
			if err != nil || progressed.OperationState != tc.state {
				t.Fatalf("terminal operation = %+v, %v", progressed, err)
			}
			if _, err := store.Advance(ctx, waiting, StatusWaiting, OperationProgress{}, "", now); !errors.Is(err, ErrLeaseLost) {
				t.Fatalf("same-phase write based on stale operation state = %v", err)
			}
			if _, err := store.Advance(ctx, progressed, StatusWaiting, pending, "", now); !errors.Is(err, ErrInvalidTransition) {
				t.Fatalf("terminal operation regression = %v", err)
			}
			if err := store.Release(ctx, progressed.ID, progressed.LeaseGeneration); err != nil {
				t.Fatal(err)
			}
			afterRestart := openIntentStore(t, path)
			resumed, ok, err := afterRestart.Claim(ctx, intent.ID, now, time.Second)
			if err != nil || !ok || resumed.Status != StatusWaiting || resumed.OperationState != tc.state {
				t.Fatalf("claim after restart = %+v, %t, %v", resumed, ok, err)
			}
			finished, err := afterRestart.Advance(ctx, resumed, tc.intentStatus, OperationProgress{}, tc.failure, now)
			if err != nil || finished.OperationID != terminal.ID || finished.OperationState != tc.state || finished.FailureCode != tc.failure {
				t.Fatalf("terminal intent = %+v, %v", finished, err)
			}
			if deduplicated, err := afterRestart.Reserve(ctx, request); err != nil || deduplicated != finished {
				t.Fatalf("request after terminal intent = %+v, %v", deduplicated, err)
			}
		})
	}
}
