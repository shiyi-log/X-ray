package registry

import (
	"context"
	"errors"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

func openScaleInRegistry(t *testing.T, path string) *gorm.DB {
	t.Helper()
	db, err := gorm.Open(sqlite.Open(path+"?_journal_mode=WAL&_busy_timeout=5000&_txlock=immediate"), &gorm.Config{Logger: logger.Discard})
	if err != nil {
		t.Fatal(err)
	}
	sqlDB, err := db.DB()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = sqlDB.Close() })
	return db
}

func newScaleInRegistryFixture(t *testing.T) (string, *gorm.DB, CleanupRequest, model.Inbound) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "cleanup.db")
	db := openScaleInRegistry(t, path)
	if err := db.AutoMigrate(&model.Node{}, &model.Inbound{}, &model.ClientInbound{}, &model.LightsailManagedNode{}, &model.LightsailCleanupIntent{}); err != nil {
		t.Fatal(err)
	}
	node := model.Node{Name: "managed-shrinking", Address: "192.0.2.20"}
	if err := db.Create(&node).Error; err != nil {
		t.Fatal(err)
	}
	managed := model.LightsailManagedNode{AccountID: "123456789012", ProfileName: "pool-profile", Region: "us-east-1", InstanceName: "xray-shrinking", NodeID: node.Id, State: ManagedNodeReady}
	if err := db.Create(&managed).Error; err != nil {
		t.Fatal(err)
	}
	inbound := model.Inbound{UserId: 1, Enable: true, Port: 443, Tag: "shrinking-inbound", NodeID: &node.Id}
	if err := db.Create(&inbound).Error; err != nil {
		t.Fatal(err)
	}
	request := CleanupRequest{IdempotencyKey: "fixture-shrink", AccountID: managed.AccountID, ProfileName: managed.ProfileName, Region: managed.Region, InstanceName: managed.InstanceName}
	return path, db, request, inbound
}

func TestCleanupLeaseFencesAndCommitsPanelChangesWithPhase(t *testing.T) {
	ctx := context.Background()
	path, db, request, inbound := newScaleInRegistryFixture(t)
	first := New(db)
	restarted := New(openScaleInRegistry(t, path))
	prepared, err := first.BeginCleanupContext(ctx, request)
	if err != nil {
		t.Fatal(err)
	}
	now := time.Date(2026, 12, 10, 16, 0, 0, 0, time.UTC)
	ttl := time.Minute
	claimed, ok, err := first.ClaimCleanup(ctx, prepared.Id, now, ttl)
	if err != nil || !ok {
		t.Fatalf("claim = %v, %v", ok, err)
	}
	cutover := now.Add(ttl)
	if _, ok, err := restarted.ClaimCleanup(ctx, prepared.Id, cutover.Add(-time.Millisecond), ttl); err != nil || ok {
		t.Fatalf("overlapping lease = %v, %v", ok, err)
	}
	drainUntil := cutover.Add(time.Second)
	progress := CleanupProgress{ResourceID: "instance-generation-a", DrainUntil: drainUntil.UnixMilli()}
	drain := func(tx *gorm.DB) error {
		return tx.Model(&inbound).Update("exclude_from_sub", true).Error
	}
	abort := errors.New("stop before committing the stage")
	if _, err := first.AdvanceCleanup(ctx, claimed, CleanupDrained, progress, now, func(tx *gorm.DB) error {
		if err := drain(tx); err != nil {
			return err
		}
		return abort
	}); !errors.Is(err, abort) {
		t.Fatalf("callback abort = %v", err)
	}
	afterAbort, err := restarted.GetCleanup(ctx, prepared.Id)
	if err != nil || afterAbort.Phase != CleanupPrepared || afterAbort.CloudResourceID != "" {
		t.Fatalf("stage did not roll back: %#v, %v", afterAbort, err)
	}
	var afterInbound model.Inbound
	if err := db.First(&afterInbound, inbound.Id).Error; err != nil || afterInbound.ExcludeFromSub {
		t.Fatalf("panel change did not roll back: %v, %v", afterInbound.ExcludeFromSub, err)
	}
	if paused, err := CleanupTrafficPaused(db, prepared.NodeID); err != nil || paused {
		t.Fatalf("traffic paused before drain committed: %v, %v", paused, err)
	}
	if _, err := first.AdvanceCleanup(ctx, claimed, CleanupDrained, progress, cutover, drain); !errors.Is(err, ErrCleanupLeaseLost) {
		t.Fatalf("expired writer = %v", err)
	}
	reclaimed, ok, err := restarted.ClaimCleanup(ctx, prepared.Id, cutover, ttl)
	if err != nil || !ok || reclaimed.LeaseGeneration != claimed.LeaseGeneration+1 {
		t.Fatalf("boundary takeover = %#v, %v, %v", reclaimed, ok, err)
	}
	if err := first.ReleaseCleanup(ctx, prepared.Id, claimed.LeaseGeneration); err != nil {
		t.Fatal(err)
	}
	drained, err := restarted.AdvanceCleanup(ctx, reclaimed, CleanupDrained, progress, cutover, drain)
	if err != nil || drained.Phase != CleanupDrained || drained.CloudResourceID != progress.ResourceID {
		t.Fatalf("drain = %#v, %v", drained, err)
	}
	if err := db.First(&afterInbound, inbound.Id).Error; err != nil || !afterInbound.ExcludeFromSub {
		t.Fatalf("panel change did not commit: %v, %v", afterInbound.ExcludeFromSub, err)
	}
	if paused, err := CleanupTrafficPaused(db, prepared.NodeID); err != nil || !paused {
		t.Fatalf("traffic not paused after drain: %v, %v", paused, err)
	}

	apply := func(*gorm.DB) error { return nil }
	if _, err := restarted.AdvanceCleanup(ctx, drained, CleanupDeleteRequested, CleanupProgress{}, cutover, apply); !errors.Is(err, ErrCleanupTransition) {
		t.Fatalf("accepted skipped tail collection: %v", err)
	}
	if _, err := restarted.AdvanceCleanup(ctx, drained, CleanupTrafficCollected, CleanupProgress{ResourceID: "replacement"}, cutover, apply); !errors.Is(err, ErrCleanupTransition) {
		t.Fatalf("replaced pinned resource: %v", err)
	}
	if _, err := restarted.AdvanceCleanup(ctx, drained, CleanupTrafficCollected, CleanupProgress{}, cutover, apply); !errors.Is(err, ErrCleanupTransition) {
		t.Fatalf("collected before drain deadline: %v", err)
	}
	collected, err := restarted.AdvanceCleanup(ctx, drained, CleanupTrafficCollected, CleanupProgress{}, drainUntil, apply)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := restarted.AdvanceCleanup(ctx, collected, CleanupDeleteRequested, CleanupProgress{}, drainUntil, func(*gorm.DB) error { return abort }); !errors.Is(err, abort) {
		t.Fatalf("delete invariant rollback = %v", err)
	}
	requested, err := restarted.AdvanceCleanup(ctx, collected, CleanupDeleteRequested, CleanupProgress{}, drainUntil, apply)
	if err != nil {
		t.Fatal(err)
	}
	receipt := CleanupProgress{OperationID: "delete-receipt-a"}
	requested, err = restarted.AdvanceCleanup(ctx, requested, CleanupDeleteRequested, receipt, drainUntil, nil)
	if err != nil || requested.DeleteOperationID != receipt.OperationID {
		t.Fatalf("persist receipt = %#v, %v", requested, err)
	}
	if _, err := restarted.AdvanceCleanup(ctx, requested, CleanupDeleteRequested, CleanupProgress{OperationID: "different-receipt"}, drainUntil, nil); !errors.Is(err, ErrCleanupTransition) {
		t.Fatalf("replaced deletion receipt: %v", err)
	}
	if got, err := first.GetCleanup(ctx, prepared.Id); err != nil || got.DeleteOperationID != receipt.OperationID || got.CloudResourceID != progress.ResourceID {
		t.Fatalf("durable identity after reopening = %#v, %v", got, err)
	}
	deleted, err := restarted.AdvanceCleanup(ctx, requested, CleanupInstanceDeleted, CleanupProgress{}, drainUntil, nil)
	if err != nil {
		t.Fatal(err)
	}
	cleaned, err := restarted.AdvanceCleanup(ctx, deleted, CleanupPanelCleaned, CleanupProgress{}, drainUntil, apply)
	if err != nil {
		t.Fatal(err)
	}
	complete, err := restarted.AdvanceCleanup(ctx, cleaned, CleanupComplete, CleanupProgress{}, drainUntil, nil)
	if err != nil || complete.Phase != CleanupComplete {
		t.Fatalf("complete = %#v, %v", complete, err)
	}
	var managed model.LightsailManagedNode
	if err := db.First(&managed, prepared.ManagedNodeID).Error; err != nil || managed.State != ManagedNodeDeleted {
		t.Fatalf("managed node state = %s, %v", managed.State, err)
	}
	if pending, err := restarted.PendingCleanup(ctx, 5); err != nil || len(pending) != 0 {
		t.Fatalf("completed cleanup is still pending: %#v, %v", pending, err)
	}
}

func TestConcurrentCleanupClaimsAreUnique(t *testing.T) {
	ctx := context.Background()
	path, db, request, _ := newScaleInRegistryFixture(t)
	stores := []*Store{New(db), New(openScaleInRegistry(t, path))}
	ready := make(chan struct{})
	type result struct {
		intent  model.LightsailCleanupIntent
		claimed bool
		err     error
	}
	results := make(chan result, len(stores))
	var workers sync.WaitGroup
	for _, store := range stores {
		workers.Go(func() {
			<-ready
			intent, err := store.BeginCleanupContext(ctx, request)
			if err != nil {
				results <- result{err: err}
				return
			}
			intent, ok, err := store.ClaimCleanup(ctx, intent.Id, time.Unix(1796918400, 0), time.Minute)
			results <- result{intent: intent, claimed: ok, err: err}
		})
	}
	close(ready)
	workers.Wait()
	close(results)

	claimed := 0
	for got := range results {
		if got.err != nil {
			t.Fatal(got.err)
		}
		if got.claimed {
			claimed++
			if got.intent.LeaseGeneration != 1 {
				t.Fatalf("first lease generation = %d", got.intent.LeaseGeneration)
			}
		}
	}
	if claimed != 1 {
		t.Fatalf("workers with lease = %d, want 1", claimed)
	}
	pending, err := stores[0].PendingCleanup(ctx, 5)
	if err != nil || len(pending) != 1 {
		t.Fatalf("pending intents = %#v, %v", pending, err)
	}
	request.IdempotencyKey = "shrink-second-key"
	if _, err := stores[0].BeginCleanupContext(ctx, request); err == nil {
		t.Fatal("a second key reserved the same retiring node")
	}
}

func TestCleanupMigrationPreservesLegacyIntentWithoutTrustingUnverifiedDeletion(t *testing.T) {
	ctx := context.Background()
	db := openScaleInRegistry(t, filepath.Join(t.TempDir(), "legacy.db"))
	if err := db.AutoMigrate(&legacyCleanupIntent{}); err != nil {
		t.Fatal(err)
	}
	legacy := legacyCleanupIntent{
		IdempotencyKey: "shrink-legacy-request", ManagedNodeID: 7,
		AccountID: "123456789012", ProfileName: "pool-profile", Region: "us-east-1", InstanceName: "xray-legacy",
		NodeID: 42, InboundIDs: []int{23}, ClientIDs: []int{3, 4}, Phase: CleanupInstanceDeleted,
	}
	if err := db.Create(&legacy).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.AutoMigrate(&model.LightsailCleanupIntent{}); err != nil {
		t.Fatal(err)
	}
	store := New(db)
	got, err := store.GetCleanup(ctx, legacy.Id)
	if err != nil || got.Phase != legacy.Phase || got.NodeID != legacy.NodeID ||
		len(got.InboundIDs) != 1 || got.InboundIDs[0] != 23 || len(got.ClientIDs) != 2 ||
		got.CloudResourceID != "" || got.LeaseGeneration != 0 {
		t.Fatalf("legacy migration = %#v, %v", got, err)
	}
	if _, ok, err := store.ClaimCleanup(ctx, legacy.Id, time.Unix(1796918400, 0), time.Minute); err != nil || ok {
		t.Fatalf("claimed legacy deletion without cloud evidence: %v, %v", ok, err)
	}
	if pending, err := store.PendingCleanup(ctx, 5); err != nil || len(pending) != 0 {
		t.Fatalf("unverified legacy deletion is pending: %#v, %v", pending, err)
	}
}

type legacyCleanupIntent struct {
	Id             int    `gorm:"primaryKey;autoIncrement"`
	IdempotencyKey string `gorm:"not null;uniqueIndex"`
	ManagedNodeID  int    `gorm:"not null;index"`
	AccountID      string `gorm:"not null"`
	ProfileName    string `gorm:"not null"`
	Region         string `gorm:"not null"`
	InstanceName   string `gorm:"not null"`
	NodeID         int    `gorm:"not null"`
	InboundIDs     []int  `gorm:"serializer:json;not null"`
	ClientIDs      []int  `gorm:"serializer:json;not null"`
	Phase          string `gorm:"not null;index"`
	CreatedAt      int64  `gorm:"autoCreateTime:milli"`
	UpdatedAt      int64  `gorm:"autoUpdateTime:milli"`
}

func (legacyCleanupIntent) TableName() string { return "lightsail_cleanup_intents" }
