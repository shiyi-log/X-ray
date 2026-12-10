package scaleout

import (
	"context"
	"errors"
	"maps"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"

	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
)

func TestScaleOutDeduplicatesConcurrentWorkers(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	path := filepath.Join(t.TempDir(), "scaleout.db")
	firstStore, _ := openScaleOutStore(t, path, true)
	secondStore, _ := openScaleOutStore(t, path, false)
	request := testScaleOutRequest()
	started := make(chan struct{})
	release := make(chan struct{})
	cloud := &fakeScaleOutAWS{accountID: request.AccountID, started: started, release: release}
	first := New(firstStore, cloud, scaleOutNow)
	second := New(secondStore, cloud, scaleOutNow)

	start := make(chan struct{})
	reserved := make(chan scaleOutResult, 2)
	for _, worker := range []*Coordinator{first, second} {
		go func() {
			<-start
			intent, err := worker.Reserve(ctx, request)
			reserved <- scaleOutResult{intent, err}
		}()
	}
	close(start)
	initial := waitScaleOutResult(t, ctx, reserved)
	repeated := waitScaleOutResult(t, ctx, reserved)
	if initial.ID == 0 || initial.ID != repeated.ID || initial.InstanceName == "" || initial.InstanceName != repeated.InstanceName {
		t.Fatalf("reservation identities differ: first=%d/%q second=%d/%q", initial.ID, initial.InstanceName, repeated.ID, repeated.InstanceName)
	}
	if got := len(cloud.creates); got != 0 {
		t.Fatalf("reservation submitted %d cloud creates", got)
	}
	conflicting := request
	conflicting.BundleID = "medium_3_0"
	if _, err := second.Reserve(ctx, conflicting); !errors.Is(err, ErrIntentConflict) {
		t.Fatalf("reserve with changed bundle: %v", err)
	}

	submitted := startScaleOutStep(ctx, first, initial.ID)
	select {
	case <-started:
	case <-ctx.Done():
		t.Fatal("first worker did not submit to Fake AWS")
	}
	durable := checkStoredScaleOut(t, ctx, secondStore, initial.ID, StatusSubmitting, "")
	if durable.InstanceName != initial.InstanceName || durable.LeaseUntil <= scaleOutNow().UnixMilli() {
		t.Fatalf("submitting intent was not committed before create: %+v", durable)
	}

	contender := startScaleOutStep(ctx, second, initial.ID)
	waitScaleOutResult(t, ctx, contender)
	close(release)
	waitScaleOutResult(t, ctx, submitted)
	checkStoredScaleOut(t, ctx, secondStore, initial.ID, StatusWaiting, fakeScaleOutOperationID)
	if len(cloud.creates) != 1 {
		t.Fatalf("concurrent workers issued %d creates, want one", len(cloud.creates))
	}
	create := cloud.creates[0]
	wantScope := Scope{PoolID: request.PoolID, AccountID: request.AccountID, ProfileName: request.ProfileName, Region: request.Region}
	if create.Scope != wantScope || create.InstanceName != initial.InstanceName || create.AvailabilityZone != request.AvailabilityZone || create.BundleID != request.BundleID || create.BlueprintID != request.BlueprintID {
		t.Fatalf("create input does not match the reserved intent: %+v", create)
	}
	if create.Tags[PoolIDTag] != request.PoolID || create.Tags[CreateIntentTag] != initial.InstanceName {
		t.Fatalf("create omitted the ownership tags: %+v", create.Tags)
	}
}

func TestScaleOutRecoversLostCreateResponseAfterRestart(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "scaleout.db")
	store, closeDB := openScaleOutStore(t, path, true)
	request := testScaleOutRequest()
	cloud := &fakeScaleOutAWS{accountID: request.AccountID, loseResponse: true}
	worker := New(store, cloud, scaleOutNow)
	intent, err := worker.Reserve(ctx, request)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := worker.Step(ctx, intent.ID); !errors.Is(err, ErrCreateOutcomeUnknown) || errors.Is(err, errFakeResponseLost) || strings.Contains(err.Error(), errFakeResponseLost.Error()) {
		t.Fatalf("lost create response error = %v, want sanitized unknown outcome", err)
	}
	checkStoredScaleOut(t, ctx, store, intent.ID, StatusSubmitting, "")
	closeDB()

	restartedStore, _ := openScaleOutStore(t, path, false)
	restarted := New(restartedStore, cloud, scaleOutLater)
	for range 2 {
		if err := restarted.Resume(ctx, 10); err != nil {
			t.Fatal(err)
		}
		checkStoredScaleOut(t, ctx, restartedStore, intent.ID, StatusSubmitting, "")
	}
	cloud.instanceVisible = true
	cloud.instance.State = "running"
	if err := restarted.Resume(ctx, 10); err != nil {
		t.Fatal(err)
	}
	checkStoredScaleOut(t, ctx, restartedStore, intent.ID, StatusAvailable, "")
	if len(cloud.creates) != 1 || !slices.Equal(cloud.instanceLookups, []string{intent.InstanceName, intent.InstanceName, intent.InstanceName}) || len(cloud.operationLookups) != 0 {
		t.Fatalf("unexpected recovery calls: creates=%d instance lookups=%v operation lookups=%v", len(cloud.creates), cloud.instanceLookups, cloud.operationLookups)
	}
}

func TestScaleOutRecoversWhenDatabaseClosesBeforeOperationIsSaved(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	path := filepath.Join(t.TempDir(), "scaleout.db")
	store, closeDB := openScaleOutStore(t, path, true)
	request := testScaleOutRequest()
	started := make(chan struct{})
	release := make(chan struct{})
	cloud := &fakeScaleOutAWS{accountID: request.AccountID, started: started, release: release}
	worker := New(store, cloud, scaleOutNow)
	intent, err := worker.Reserve(ctx, request)
	if err != nil {
		t.Fatal(err)
	}
	submitted := startScaleOutStep(ctx, worker, intent.ID)
	select {
	case <-started:
	case <-ctx.Done():
		t.Fatal("Fake AWS did not accept the create")
	}
	closeDB()
	close(release)
	select {
	case result := <-submitted:
		if result.err == nil {
			t.Fatal("worker reported success after losing its database connection")
		}
	case <-ctx.Done():
		t.Fatal("worker did not finish after the database closed")
	}

	restartedStore, _ := openScaleOutStore(t, path, false)
	before := checkStoredScaleOut(t, ctx, restartedStore, intent.ID, StatusSubmitting, "")
	if before.LeaseUntil <= scaleOutNow().UnixMilli() {
		t.Fatalf("lease did not survive connection loss: %d", before.LeaseUntil)
	}
	restarted := New(restartedStore, cloud, scaleOutNow)
	if err := restarted.Resume(ctx, 10); err != nil {
		t.Fatal(err)
	}
	if len(cloud.instanceLookups) != 0 {
		t.Fatal("replacement worker reconciled an intent with an unexpired lease")
	}
	cloud.instanceVisible = true
	cloud.instance.State = "running"
	restarted = New(restartedStore, cloud, scaleOutLater)
	if err := restarted.Resume(ctx, 10); err != nil {
		t.Fatal(err)
	}
	checkStoredScaleOut(t, ctx, restartedStore, intent.ID, StatusAvailable, "")
	if len(cloud.creates) != 1 || !slices.Equal(cloud.instanceLookups, []string{intent.InstanceName}) {
		t.Fatalf("unexpected recovery calls: creates=%d instance lookups=%v", len(cloud.creates), cloud.instanceLookups)
	}
}

func TestScaleOutResumesSavedOperationAfterRestart(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "scaleout.db")
	store, closeDB := openScaleOutStore(t, path, true)
	request := testScaleOutRequest()
	cloud := &fakeScaleOutAWS{accountID: request.AccountID}
	worker := New(store, cloud, scaleOutNow)
	intent, err := worker.Reserve(ctx, request)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := worker.Step(ctx, intent.ID); err != nil {
		t.Fatal(err)
	}
	waiting := checkStoredScaleOut(t, ctx, store, intent.ID, StatusWaiting, fakeScaleOutOperationID)
	if waiting.OperationState != OperationPending {
		t.Fatalf("stored initial operation state = %q, want pending", waiting.OperationState)
	}
	closeDB()

	restartedStore, closeRestartedDB := openScaleOutStore(t, path, false)
	restarted := New(restartedStore, cloud, scaleOutLater)
	cloud.instanceVisible = true
	cloud.instance.State = "running"
	if err := restarted.Resume(ctx, 10); err != nil {
		t.Fatal(err)
	}
	waiting = checkStoredScaleOut(t, ctx, restartedStore, intent.ID, StatusWaiting, fakeScaleOutOperationID)
	if waiting.OperationState != OperationPending {
		t.Fatalf("operation state while the instance is running = %q, want pending", waiting.OperationState)
	}
	cloud.instanceVisible = false
	cloud.operation.State = OperationSucceeded
	if err := restarted.Resume(ctx, 10); err != nil {
		t.Fatal(err)
	}
	closeRestartedDB()

	finalStore, _ := openScaleOutStore(t, path, false)
	finalWorker := New(finalStore, cloud, scaleOutLater)
	waiting = checkStoredScaleOut(t, ctx, finalStore, intent.ID, StatusWaiting, fakeScaleOutOperationID)
	if waiting.OperationState != OperationSucceeded {
		t.Fatalf("stored operation state before instance is visible = %q, want succeeded", waiting.OperationState)
	}
	cloud.operation = CloudOperation{}
	cloud.instanceVisible = true
	cloud.instance.State = "running"
	if err := finalWorker.Resume(ctx, 10); err != nil {
		t.Fatal(err)
	}
	available := checkStoredScaleOut(t, ctx, finalStore, intent.ID, StatusAvailable, fakeScaleOutOperationID)
	if available.OperationState != OperationSucceeded {
		t.Fatalf("operation state after missing lookup = %q, want succeeded", available.OperationState)
	}
	if err := finalWorker.Resume(ctx, 10); err != nil {
		t.Fatal(err)
	}
	if len(cloud.creates) != 1 || !slices.Equal(cloud.operationLookups, []string{fakeScaleOutOperationID, fakeScaleOutOperationID, fakeScaleOutOperationID}) || !slices.Equal(cloud.instanceLookups, []string{intent.InstanceName, intent.InstanceName, intent.InstanceName}) {
		t.Fatalf("unexpected recovery calls: creates=%d instance lookups=%v operation lookups=%v", len(cloud.creates), cloud.instanceLookups, cloud.operationLookups)
	}
}

func TestScaleOutPersistsDefinitiveOperationFailure(t *testing.T) {
	for _, scenario := range []struct {
		name        string
		finalStatus string
		failureCode string
	}{
		{name: "operation and instance no longer visible", finalStatus: StatusFailed, failureCode: FailureCloudOperationFailed},
		{name: "owned instance is running", finalStatus: StatusAvailable},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			ctx := context.Background()
			path := filepath.Join(t.TempDir(), "scaleout.db")
			store, closeDB := openScaleOutStore(t, path, true)
			request := testScaleOutRequest()
			cloud := &fakeScaleOutAWS{accountID: request.AccountID}
			worker := New(store, cloud, scaleOutNow)
			intent, err := worker.Reserve(ctx, request)
			if err != nil {
				t.Fatal(err)
			}
			if _, err := worker.Step(ctx, intent.ID); err != nil {
				t.Fatal(err)
			}
			cloud.operation.State = OperationFailed
			cloud.instanceVisible = true
			if err := worker.Resume(ctx, 10); err != nil {
				t.Fatal(err)
			}
			closeDB()

			restartedStore, _ := openScaleOutStore(t, path, false)
			restarted := New(restartedStore, cloud, scaleOutLater)
			waiting := checkStoredScaleOut(t, ctx, restartedStore, intent.ID, StatusWaiting, fakeScaleOutOperationID)
			if waiting.OperationState != OperationFailed || waiting.FailureCode != "" {
				t.Fatalf("stored operation state/failure code while an instance exists = %q/%q", waiting.OperationState, waiting.FailureCode)
			}
			if scenario.finalStatus == StatusFailed {
				cloud.operation = CloudOperation{}
				cloud.instanceVisible = false
			} else {
				cloud.instance.State = "running"
			}
			if err := restarted.Resume(ctx, 10); err != nil {
				t.Fatal(err)
			}
			final := checkStoredScaleOut(t, ctx, restartedStore, intent.ID, scenario.finalStatus, fakeScaleOutOperationID)
			if final.OperationState != OperationFailed || final.FailureCode != scenario.failureCode {
				t.Fatalf("terminal operation state/failure code = %q/%q", final.OperationState, final.FailureCode)
			}
			if err := restarted.Resume(ctx, 10); err != nil {
				t.Fatal(err)
			}
			if len(cloud.creates) != 1 || !slices.Equal(cloud.operationLookups, []string{fakeScaleOutOperationID, fakeScaleOutOperationID}) || !slices.Equal(cloud.instanceLookups, []string{intent.InstanceName, intent.InstanceName}) {
				t.Fatalf("unexpected failure reconciliation calls: creates=%d instance lookups=%v operation lookups=%v", len(cloud.creates), cloud.instanceLookups, cloud.operationLookups)
			}
		})
	}
}

func TestScaleOutRejectsAccountMismatchBeforeCreate(t *testing.T) {
	ctx := context.Background()
	store, _ := openScaleOutStore(t, filepath.Join(t.TempDir(), "scaleout.db"), true)
	request := testScaleOutRequest()
	cloud := &fakeScaleOutAWS{accountID: "210987654321"}
	worker := New(store, cloud, scaleOutNow)
	intent, err := worker.Reserve(ctx, request)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := worker.Step(ctx, intent.ID); !errors.Is(err, ErrAccountIdentity) {
		t.Fatalf("mismatched account error = %v, want account identity error", err)
	}
	checkStoredScaleOut(t, ctx, store, intent.ID, StatusReserved, "")
	if len(cloud.creates) != 0 || len(cloud.instanceLookups) != 0 || len(cloud.operationLookups) != 0 {
		t.Fatal("mismatched account was contacted for an instance or operation")
	}
}

func TestScaleOutRejectsUnownedInstanceWithMatchingName(t *testing.T) {
	ctx := context.Background()
	store, _ := openScaleOutStore(t, filepath.Join(t.TempDir(), "scaleout.db"), true)
	request := testScaleOutRequest()
	cloud := &fakeScaleOutAWS{accountID: request.AccountID, loseResponse: true}
	worker := New(store, cloud, scaleOutNow)
	intent, err := worker.Reserve(ctx, request)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := worker.Step(ctx, intent.ID); !errors.Is(err, ErrCreateOutcomeUnknown) {
		t.Fatalf("lost create response error = %v", err)
	}
	cloud.instanceVisible = true
	cloud.instance.State = "running"
	cloud.instance.Tags[CreateIntentTag] = "different-intent"
	if _, err := worker.Step(ctx, intent.ID); !errors.Is(err, ErrResourceIdentity) {
		t.Fatalf("unowned instance error = %v, want resource identity error", err)
	}
	checkStoredScaleOut(t, ctx, store, intent.ID, StatusSubmitting, "")
	if len(cloud.creates) != 1 {
		t.Fatalf("reconciliation issued %d creates, want one", len(cloud.creates))
	}
}

func openScaleOutStore(t *testing.T, path string, migrate bool) (*Store, func()) {
	t.Helper()
	db, err := gorm.Open(sqlite.Open(path+"?_journal_mode=WAL&_busy_timeout=10000&_txlock=immediate"), &gorm.Config{Logger: logger.Discard})
	if err != nil {
		t.Fatalf("open isolated SQLite: %v", err)
	}
	connection, err := db.DB()
	if err != nil {
		t.Fatal(err)
	}
	closeDB := sync.OnceFunc(func() {
		if err := connection.Close(); err != nil {
			t.Errorf("close isolated SQLite: %v", err)
		}
	})
	t.Cleanup(closeDB)
	if migrate {
		if err := db.AutoMigrate(&model.LightsailCreateIntent{}); err != nil {
			t.Fatalf("migrate isolated SQLite: %v", err)
		}
	}
	return NewStore(db), closeDB
}

func checkStoredScaleOut(t *testing.T, ctx context.Context, store *Store, id int64, status, operationID string) model.LightsailCreateIntent {
	t.Helper()
	intent, err := store.Get(ctx, id)
	if err != nil {
		t.Fatal(err)
	}
	if intent.Status != status || intent.OperationID != operationID {
		t.Fatalf("stored scale-out = %q/%q, want %q/%q", intent.Status, intent.OperationID, status, operationID)
	}
	if operationID == "" && intent.OperationState != "" {
		t.Fatalf("stored operation state without an operation ID: %q", intent.OperationState)
	}
	return intent
}

func testScaleOutRequest() Request {
	return Request{
		PoolID: "pool-test", AccountID: "123456789012", ProfileName: "fake-profile", Region: "us-east-1",
		IdempotencyKey: "scale-out-slot-0001", AvailabilityZone: "us-east-1a", BundleID: "small_3_0", BlueprintID: "ubuntu_24_04",
	}
}

func scaleOutNow() time.Time {
	return time.Date(2026, 12, 10, 12, 0, 0, 0, time.UTC)
}

func scaleOutLater() time.Time {
	return scaleOutNow().Add(time.Hour)
}

type scaleOutResult struct {
	model.LightsailCreateIntent
	err error
}

func startScaleOutStep(ctx context.Context, worker *Coordinator, id int64) <-chan scaleOutResult {
	done := make(chan scaleOutResult, 1)
	go func() {
		intent, err := worker.Step(ctx, id)
		done <- scaleOutResult{intent, err}
	}()
	return done
}

func waitScaleOutResult(t *testing.T, ctx context.Context, done <-chan scaleOutResult) model.LightsailCreateIntent {
	t.Helper()
	select {
	case result := <-done:
		if result.err != nil {
			t.Fatal(result.err)
		}
		return result.LightsailCreateIntent
	case <-ctx.Done():
		t.Fatal("scale-out worker did not finish")
		return model.LightsailCreateIntent{}
	}
}

const fakeScaleOutOperationID = "fake-op-scale-out"

var errFakeResponseLost = errors.New("fake transport lost the create response")

type fakeScaleOutAWS struct {
	mu               sync.Mutex
	accountID        string
	loseResponse     bool
	started          chan struct{}
	release          chan struct{}
	creates          []CreateRequest
	instance         CloudInstance
	instanceVisible  bool
	operation        CloudOperation
	instanceLookups  []string
	operationLookups []string
}

func (f *fakeScaleOutAWS) AccountID(context.Context, string) (string, error) {
	return f.accountID, nil
}

func (f *fakeScaleOutAWS) CreateInstance(ctx context.Context, request CreateRequest) (CloudOperation, error) {
	f.mu.Lock()
	f.creates = append(f.creates, request)
	f.instance = CloudInstance{Name: request.InstanceName, State: "pending", Tags: maps.Clone(request.Tags)}
	f.operation = CloudOperation{ID: fakeScaleOutOperationID, InstanceName: request.InstanceName, State: OperationPending}
	operation := f.operation
	if len(f.creates) == 1 && f.started != nil {
		close(f.started)
	}
	f.mu.Unlock()

	if f.release != nil {
		select {
		case <-f.release:
		case <-ctx.Done():
			return CloudOperation{}, ctx.Err()
		}
	}
	if f.loseResponse {
		return CloudOperation{}, errFakeResponseLost
	}
	return operation, nil
}

func (f *fakeScaleOutAWS) GetInstance(_ context.Context, scope Scope, name string) (CloudInstance, bool, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.instanceLookups = append(f.instanceLookups, name)
	if len(f.creates) == 0 || f.creates[0].Scope != scope || !f.instanceVisible || f.instance.Name != name {
		return CloudInstance{}, false, nil
	}
	return f.instance, true, nil
}

func (f *fakeScaleOutAWS) GetOperation(_ context.Context, scope Scope, id string) (CloudOperation, bool, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.operationLookups = append(f.operationLookups, id)
	if len(f.creates) == 0 || f.creates[0].Scope != scope || f.operation.ID != id {
		return CloudOperation{}, false, nil
	}
	return f.operation, true, nil
}
