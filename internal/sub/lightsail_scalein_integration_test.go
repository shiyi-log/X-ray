package sub

import (
	"context"
	"errors"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"gorm.io/gorm"

	"github.com/mhsanaei/3x-ui/v3/internal/database"
	"github.com/mhsanaei/3x-ui/v3/internal/database/dbtest"
	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/registry"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/scalein"
	"github.com/mhsanaei/3x-ui/v3/internal/web/runtime"
	"github.com/mhsanaei/3x-ui/v3/internal/web/service"
	"github.com/mhsanaei/3x-ui/v3/internal/xray"
)

const (
	scaleInSubID = "scale-in-shared"
	scaleInEmail = "scale-in-shared@example.test"
)

func TestLightsailScaleInRestartsWithoutStrandingSharedClient(t *testing.T) {
	fixture := newScaleInFixture(t)
	ctx := context.Background()
	worker := fixture.worker()
	intent, err := worker.Reserve(ctx, fixture.request)
	if err != nil || intent.Phase != registry.CleanupPrepared {
		t.Fatalf("reserve cleanup: phase=%q, error=%v", intent.Phase, err)
	}
	id := intent.Id
	repeated, err := worker.Reserve(ctx, fixture.request)
	if err != nil || repeated.Id != id {
		t.Fatalf("reserve same intent again: id=%d, error=%v", repeated.Id, err)
	}
	fixture.checkSubscription(t, true, 100, 200)

	expectScaleInStep(t, worker, id, registry.CleanupDrained)
	fixture.checkSubscription(t, false, 100, 200)
	fixture.checkPanelExists(t)
	if fixture.snapshotCalls != 0 || fixture.cloud.deleteCalls != 0 {
		t.Fatal("drain performed early traffic collection or cloud deletion")
	}

	worker = fixture.reopen(t)
	expectScaleInStep(t, worker, id, registry.CleanupDrained)
	if fixture.snapshotCalls != 0 {
		t.Fatal("restart bypassed the persisted drain grace period")
	}

	fixture.now = fixture.now.Add(scalein.DrainGracePeriod)
	fixture.tailErr = errors.New("simulated tail fetch failure")
	_, _ = worker.Step(ctx, id)
	fixture.checkPhase(t, id, registry.CleanupDrained)
	fixture.tailErr = nil
	fixture.tail.OnlineEmails = []string{scaleInEmail}
	_, _ = worker.Step(ctx, id)
	fixture.checkPhase(t, id, registry.CleanupDrained)
	if fixture.cloud.deleteCalls != 0 {
		t.Fatal("cloud delete ran despite unavailable or active tail traffic")
	}
	fixture.checkSubscription(t, false, 100, 200)

	fixture.tail.OnlineEmails = []string{}
	expectScaleInStep(t, worker, id, registry.CleanupTrafficCollected)
	fixture.checkSubscription(t, false, 120, 230)
	fixture.checkPanelExists(t)

	worker = fixture.reopen(t)
	fixture.tail.Inbounds[0].ClientStats[0].Up = 65
	fixture.tail.Inbounds[0].ClientStats[0].Down = 105
	fixture.tail.Inbounds[1].ClientStats[0].Up = 70
	fixture.tail.Inbounds[1].ClientStats[0].Down = 100
	fixture.tail.OnlineEmails = []string{scaleInEmail}
	_, _ = worker.Step(ctx, id)
	fixture.checkPhase(t, id, registry.CleanupTrafficCollected)
	if fixture.cloud.deleteCalls != 0 {
		t.Fatal("cloud delete proceeded after the node reported new active traffic")
	}
	fixture.checkSubscription(t, false, 120, 230)

	fixture.tail.OnlineEmails = []string{}
	fixture.cloud.loseDeleteResponse = true
	_, err = worker.Step(ctx, id)
	if !errors.Is(err, scalein.ErrDeleteOutcomeUnknown) {
		t.Fatalf("lost DELETE response = %v, want unknown outcome", err)
	}
	fixture.checkPhase(t, id, registry.CleanupDeleteRequested)
	if fixture.cloud.deleteCalls != 1 || fixture.cloud.deletedID != fixture.originalCloudID {
		t.Fatalf("delete calls=%d, target=%q", fixture.cloud.deleteCalls, fixture.cloud.deletedID)
	}
	fixture.checkSubscription(t, false, 130, 245)
	fixture.checkPanelExists(t)

	worker = fixture.reopen(t)
	fixture.resume(t, worker, id, registry.CleanupDeleteRequested)
	fixture.checkPanelExists(t)
	fixture.cloud.readErr = errors.New("simulated AWS lookup failure")
	_ = worker.Resume(ctx, 10)
	fixture.checkPhase(t, id, registry.CleanupDeleteRequested)
	fixture.checkPanelExists(t)
	fixture.cloud.readErr = nil
	fixture.cloud.present = false
	fixture.resume(t, worker, id, registry.CleanupInstanceDeleted)
	fixture.checkPanelExists(t)

	worker = fixture.reopen(t)
	if err := database.GetDB().Exec(`
CREATE TRIGGER force_scale_in_cleanup_retry
BEFORE DELETE ON inbounds
BEGIN
  SELECT RAISE(ABORT, 'simulated cleanup failure');
END
`).Error; err != nil {
		t.Fatal(err)
	}
	if err := worker.Resume(ctx, 10); err == nil {
		t.Fatal("cleanup failure did not interrupt recovery")
	}
	fixture.checkPhase(t, id, registry.CleanupInstanceDeleted)
	fixture.checkPanelExists(t)
	fixture.checkSubscription(t, false, 130, 245)
	if err := database.GetDB().Exec("DROP TRIGGER force_scale_in_cleanup_retry").Error; err != nil {
		t.Fatal(err)
	}
	worker = fixture.reopen(t)
	fixture.resume(t, worker, id, registry.CleanupPanelCleaned)
	fixture.resume(t, worker, id, registry.CleanupComplete)
	fixture.resume(t, worker, id, registry.CleanupComplete)
	if fixture.cloud.deleteCalls != 1 || fixture.snapshotCalls != 5 {
		t.Fatalf("recovery issued %d deletes and fetched %d snapshots, want 1 and 5", fixture.cloud.deleteCalls, fixture.snapshotCalls)
	}
	fixture.checkPanelCleaned(t, 130, 245)
	fixture.checkSubscription(t, false, 130, 245)
}

func TestLightsailScaleInRefusesDifferentAccountOrReplacedInstance(t *testing.T) {
	fixture := newScaleInFixture(t)
	ctx := context.Background()
	worker := fixture.worker()
	intent, err := worker.Reserve(ctx, fixture.request)
	if err != nil {
		t.Fatal(err)
	}
	fixture.cloud.account = "999999999999"
	if _, err := worker.Step(ctx, intent.Id); !errors.Is(err, scalein.ErrAccountIdentity) {
		t.Fatalf("different account error = %v", err)
	}
	fixture.checkPhase(t, intent.Id, registry.CleanupPrepared)
	fixture.checkSubscription(t, true, 100, 200)

	fixture.cloud.account = fixture.request.AccountID
	expectScaleInStep(t, worker, intent.Id, registry.CleanupDrained)
	fixture.now = fixture.now.Add(scalein.DrainGracePeriod)
	expectScaleInStep(t, worker, intent.Id, registry.CleanupTrafficCollected)

	fixture.setRetiringInboundExcluded(t, false)
	if _, err := worker.Step(ctx, intent.Id); err == nil {
		t.Fatal("cloud delete proceeded after the retiring inbound returned to subscriptions")
	}
	fixture.checkPhase(t, intent.Id, registry.CleanupTrafficCollected)
	if fixture.cloud.deleteCalls != 0 {
		t.Fatal("a stale drain state permitted cloud deletion")
	}
	fixture.setRetiringInboundExcluded(t, true)

	fixture.cloud.instance.ID = "different-cloud-resource"
	if _, err := worker.Step(ctx, intent.Id); !errors.Is(err, scalein.ErrResourceIdentity) {
		t.Fatalf("same name with different resource ID error = %v", err)
	}
	fixture.checkPhase(t, intent.Id, registry.CleanupTrafficCollected)
	fixture.checkPanelExists(t)
	if fixture.cloud.deleteCalls != 0 {
		t.Fatal("same-name replacement passed deletion guard")
	}

	fixture.cloud.instance.ID = fixture.originalCloudID
	expectScaleInStep(t, worker, intent.Id, registry.CleanupDeleteRequested)
	fixture.cloud.instance.ID = "replacement-after-delete"
	if _, err := worker.Step(ctx, intent.Id); !errors.Is(err, scalein.ErrResourceIdentity) {
		t.Fatalf("replacement cannot prove original absence: %v", err)
	}
	fixture.checkPhase(t, intent.Id, registry.CleanupDeleteRequested)
	fixture.checkPanelExists(t)
	if fixture.cloud.deleteCalls != 1 {
		t.Fatalf("deletion ran %d times after resource identity changed", fixture.cloud.deleteCalls)
	}
}

type scaleInFixture struct {
	dbPath          string
	now             time.Time
	request         registry.CleanupRequest
	cloud           *scaleInFakeAWS
	tail            *runtime.TrafficSnapshot
	tailErr         error
	snapshotCalls   int
	originalCloudID string
	retiredNode     int
	activeNode      int
	retiredInbounds []int
	activeInbound   int
	clientID        int
	managedID       int
}

func newScaleInFixture(t *testing.T) *scaleInFixture {
	t.Helper()
	t.Setenv("XUI_DB_TYPE", "sqlite")
	dir := t.TempDir()
	t.Setenv("XUI_DB_FOLDER", dir)
	dbPath := filepath.Join(dir, "lightsail-scale-in.db")
	dbtest.InitDB(t, dbPath)
	db := database.GetDB()
	retiring := model.Node{Name: "scale-in-retiring", Guid: "scale-in-retiring-guid", Scheme: "https", Address: "203.0.113.10", Port: 2053, Enable: true}
	active := model.Node{Name: "scale-in-surviving", Guid: "scale-in-surviving-guid", Scheme: "https", Address: "203.0.113.11", Port: 2053, Enable: true}
	seedScaleIn(t, &retiring)
	seedScaleIn(t, &active)
	managed := model.LightsailManagedNode{
		AccountID: "123456789012", ProfileName: "scalein-profile", Region: "us-east-1",
		InstanceName: "xray-scalein-retiring", NodeID: retiring.Id, State: registry.ManagedNodeReady,
	}
	seedScaleIn(t, &managed)
	client := model.ClientRecord{
		Email: scaleInEmail, SubID: scaleInSubID, UUID: "11111111-2222-4333-8444-555555555555", Enable: true,
	}
	seedScaleIn(t, &client)
	inbounds := []model.Inbound{
		newScaleInInbound("retiring-first", 24401, retiring.Id),
		newScaleInInbound("retiring-second", 24402, retiring.Id),
		newScaleInInbound("surviving", 24403, active.Id),
	}
	for i := range inbounds {
		seedScaleIn(t, &inbounds[i])
		seedScaleIn(t, &model.ClientInbound{ClientId: client.Id, InboundId: inbounds[i].Id})
	}
	sources := []model.Inbound{
		{UserId: 1, Tag: "first-source", Port: 24404},
		{UserId: 1, Tag: "second-source", Port: 24405},
	}
	for i := range sources {
		seedScaleIn(t, &sources[i])
		seedScaleIn(t, &model.LightsailInboundReplica{SourceInboundID: sources[i].Id, NodeID: retiring.Id, ReplicaInboundID: inbounds[i].Id})
	}
	seedScaleIn(t, &xray.ClientTraffic{InboundId: inbounds[0].Id, Email: client.Email, Enable: true, Up: 100, Down: 200, Total: 1000})
	seedScaleIn(t, &model.NodeClientTraffic{NodeId: retiring.Id, Email: client.Email, Up: 40, Down: 60})
	seedScaleIn(t, &model.NodeClientTraffic{NodeId: active.Id, Email: client.Email, Up: 15, Down: 25})
	if err := db.Model(&retiring).Update("status", "online").Error; err != nil {
		t.Fatal(err)
	}

	scope := scalein.Scope{AccountID: managed.AccountID, ProfileName: managed.ProfileName, Region: managed.Region}
	cloud := &scaleInFakeAWS{
		account: managed.AccountID, scope: scope, present: true,
		instance: scalein.CloudInstance{ID: "fake-cloud-retiring-identity", Name: managed.InstanceName, Tags: map[string]string{
			lightsail.ManagedByTag: lightsail.ManagedByValue, lightsail.ProjectTag: lightsail.ProjectValue,
			lightsail.AccountIDTag: managed.AccountID, lightsail.ProfileNameTag: managed.ProfileName,
		}},
	}
	return &scaleInFixture{
		dbPath: dbPath, now: time.Date(2026, 12, 10, 16, 0, 0, 0, time.UTC),
		request: registry.CleanupRequest{
			IdempotencyKey: "scalein-delete-0001", AccountID: managed.AccountID, ProfileName: managed.ProfileName,
			Region: managed.Region, InstanceName: managed.InstanceName,
		},
		cloud: cloud, originalCloudID: cloud.instance.ID,
		tail: &runtime.TrafficSnapshot{
			OnlineEmails: []string{},
			Inbounds: []*model.Inbound{
				{Tag: inbounds[0].Tag, ClientStats: []xray.ClientTraffic{{Email: client.Email, Up: 55, Down: 90, Enable: false}}},
				{Tag: inbounds[1].Tag, ClientStats: []xray.ClientTraffic{{Email: client.Email, Up: 60, Down: 85, Enable: false}}},
			},
		},
		retiredNode: retiring.Id, activeNode: active.Id, retiredInbounds: []int{inbounds[0].Id, inbounds[1].Id},
		activeInbound: inbounds[2].Id, clientID: client.Id, managedID: managed.Id,
	}
}

func newScaleInInbound(tag string, port, node int) model.Inbound {
	return model.Inbound{
		UserId: 1, NodeID: &node, Tag: tag, Port: port, Enable: true, Protocol: model.VLESS,
		Remark: tag, Settings: `{"clients":[],"decryption":"none"}`, StreamSettings: `{"network":"tcp","security":"none"}`,
	}
}

func seedScaleIn(t *testing.T, value any) {
	t.Helper()
	if err := database.GetDB().Create(value).Error; err != nil {
		t.Fatalf("seed %T: %v", value, err)
	}
}

func (f *scaleInFixture) worker() *scalein.Coordinator {
	db := database.GetDB()
	panel := service.NewLightsailScaleInPanel(db, func(_ context.Context, nodeID int) (*runtime.TrafficSnapshot, error) {
		f.snapshotCalls++
		if nodeID != f.retiredNode {
			return nil, errors.New("unexpected node in tail snapshot request")
		}
		return f.tail, f.tailErr
	})
	return scalein.New(registry.New(db), f.cloud, panel, func() time.Time { return f.now })
}

func (f *scaleInFixture) reopen(t *testing.T) *scalein.Coordinator {
	t.Helper()
	if err := database.CloseDB(); err != nil {
		t.Fatalf("close SQLite: %v", err)
	}
	if err := database.InitDB(f.dbPath); err != nil {
		t.Fatalf("reopen SQLite: %v", err)
	}
	return f.worker()
}

func expectScaleInStep(t *testing.T, worker *scalein.Coordinator, id int, phase string) {
	t.Helper()
	got, err := worker.Step(context.Background(), id)
	if err != nil || got.Phase != phase {
		t.Fatalf("step cleanup %d: phase=%q, want %q, err=%v", id, got.Phase, phase, err)
	}
}

func (f *scaleInFixture) resume(t *testing.T, worker *scalein.Coordinator, id int, phase string) {
	t.Helper()
	if err := worker.Resume(context.Background(), 10); err != nil {
		t.Fatalf("resume cleanup: %v", err)
	}
	f.checkPhase(t, id, phase)
}

func (f *scaleInFixture) checkPhase(t *testing.T, id int, phase string) {
	t.Helper()
	var intent model.LightsailCleanupIntent
	if err := database.GetDB().First(&intent, id).Error; err != nil || intent.Phase != phase {
		t.Fatalf("persisted cleanup %d: phase=%q, want %q, err=%v", id, intent.Phase, phase, err)
	}
}

func (f *scaleInFixture) setRetiringInboundExcluded(t *testing.T, excluded bool) {
	t.Helper()
	if err := database.GetDB().Model(&model.Inbound{}).Where("id = ?", f.retiredInbounds[0]).Update("exclude_from_sub", excluded).Error; err != nil {
		t.Fatal(err)
	}
}

func (f *scaleInFixture) checkSubscription(t *testing.T, retirementVisible bool, up, down int64) {
	t.Helper()
	sub := NewSubService("")
	links, _, _, traffic, err := sub.GetSubs(scaleInSubID, "subscription.example.test")
	if err != nil {
		t.Fatalf("read subscription: %v", err)
	}
	checkEndpoints := func(label, output string) {
		t.Helper()
		if !strings.Contains(output, "24403") || strings.Contains(output, "24401") != retirementVisible || strings.Contains(output, "24402") != retirementVisible {
			t.Fatalf("%s returned the wrong endpoints after retirement visibility=%t", label, retirementVisible)
		}
	}
	checkEndpoints("raw", strings.Join(links, "\n"))
	if traffic.Up != up || traffic.Down != down {
		t.Fatalf("shared subscription usage = %d/%d, want %d/%d", traffic.Up, traffic.Down, up, down)
	}
	clash, _, err := NewSubClashService(false, "", false, sub).GetClash(scaleInSubID, "subscription.example.test")
	if err != nil {
		t.Fatalf("read Clash subscription: %v", err)
	}
	checkEndpoints("clash", clash)
	json, _, err := NewSubJsonService("", "", "", "", sub).GetJson(scaleInSubID, "subscription.example.test", false)
	if err != nil {
		t.Fatalf("read JSON subscription: %v", err)
	}
	checkEndpoints("JSON", json)
}

func (f *scaleInFixture) checkPanelExists(t *testing.T) {
	t.Helper()
	db := database.GetDB()
	var node model.Node
	if err := db.First(&node, f.retiredNode).Error; err != nil {
		t.Fatalf("retiring panel node removed before deletion confirmation: %v", err)
	}
	var inbounds int64
	if err := db.Model(&model.Inbound{}).Where("node_id = ?", f.retiredNode).Count(&inbounds).Error; err != nil || inbounds != int64(len(f.retiredInbounds)) {
		t.Fatalf("found %d retiring inbounds before confirmation, err=%v", inbounds, err)
	}
}

func (f *scaleInFixture) checkPanelCleaned(t *testing.T, up, down int64) {
	t.Helper()
	db := database.GetDB()
	if err := db.First(&model.Node{}, f.retiredNode).Error; !errors.Is(err, gorm.ErrRecordNotFound) {
		t.Fatalf("retired panel node still exists, err=%v", err)
	}
	for _, check := range []struct {
		row   any
		where string
		arg   any
	}{
		{&model.Inbound{}, "node_id = ?", f.retiredNode},
		{&model.ClientInbound{}, "inbound_id IN ?", f.retiredInbounds},
		{&model.LightsailInboundReplica{}, "node_id = ?", f.retiredNode},
		{&model.NodeClientTraffic{}, "node_id = ?", f.retiredNode},
	} {
		var count int64
		if err := db.Model(check.row).Where(check.where, check.arg).Count(&count).Error; err != nil || count != 0 {
			t.Fatalf("retired %T count=%d, err=%v", check.row, count, err)
		}
	}
	var managed model.LightsailManagedNode
	if err := db.First(&managed, f.managedID).Error; err != nil || managed.State != registry.ManagedNodeDeleted {
		t.Fatalf("managed record state=%q, err=%v", managed.State, err)
	}
	var client model.ClientRecord
	if err := db.First(&client, f.clientID).Error; err != nil || !client.Enable || client.Email != scaleInEmail {
		t.Fatalf("shared master lost, disabled or changed: %v", err)
	}
	if err := db.Where("client_id = ? AND inbound_id = ?", f.clientID, f.activeInbound).First(&model.ClientInbound{}).Error; err != nil {
		t.Fatalf("surviving client association missing: %v", err)
	}
	var baseline model.NodeClientTraffic
	if err := db.Where("node_id = ? AND email = ?", f.activeNode, scaleInEmail).First(&baseline).Error; err != nil || baseline.Up != 15 || baseline.Down != 25 {
		t.Fatalf("survivor's usage baseline changed: %d/%d, err=%v", baseline.Up, baseline.Down, err)
	}
	var traffic xray.ClientTraffic
	if err := db.Where("email = ?", scaleInEmail).First(&traffic).Error; err != nil ||
		traffic.InboundId != f.activeInbound || !traffic.Enable || traffic.Up != up || traffic.Down != down || traffic.Total != 1000 {
		t.Fatalf("shared usage row was not preserved and reanchored: inbound=%d, up/down=%d/%d, err=%v", traffic.InboundId, traffic.Up, traffic.Down, err)
	}
}

type scaleInFakeAWS struct {
	account            string
	scope              scalein.Scope
	instance           scalein.CloudInstance
	present            bool
	readErr            error
	loseDeleteResponse bool
	deleteCalls        int
	deletedID          string
}

func (f *scaleInFakeAWS) AccountID(_ context.Context, profile string) (string, error) {
	if profile != f.scope.ProfileName {
		return "", errors.New("unexpected fake AWS profile")
	}
	return f.account, nil
}

func (f *scaleInFakeAWS) GetInstance(_ context.Context, scope scalein.Scope, name string) (scalein.CloudInstance, bool, error) {
	if scope != f.scope || name != f.instance.Name {
		return scalein.CloudInstance{}, false, errors.New("unexpected fake AWS lookup")
	}
	return f.instance, f.present, f.readErr
}

func (f *scaleInFakeAWS) DeleteInstance(_ context.Context, scope scalein.Scope, instance scalein.CloudInstance) (string, error) {
	f.deleteCalls++
	f.deletedID = instance.ID
	if scope != f.scope || instance.ID != f.instance.ID || instance.Name != f.instance.Name {
		return "", errors.New("unexpected fake AWS delete target")
	}
	if f.loseDeleteResponse {
		return "", errors.New("simulated delete response loss")
	}
	return "fake-delete-operation", nil
}
