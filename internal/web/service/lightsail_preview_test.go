package service

import (
	"context"
	"errors"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/mhsanaei/3x-ui/v3/internal/database"
	"github.com/mhsanaei/3x-ui/v3/internal/database/dbtest"
	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/awsread"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/registry"
)

const (
	previewTestAccount = "012345678901"
	previewTestProfile = "lightsail-test"
)

type fakePreviewReader struct {
	account   string
	inventory map[string][]awsread.Instance
	failed    string
	calls     []string
}

func (f *fakePreviewReader) Identity(context.Context) (awsread.Identity, error) {
	return awsread.Identity{AccountID: f.account}, nil
}

func (f *fakePreviewReader) ListInstances(_ context.Context, region string) ([]awsread.Instance, error) {
	f.calls = append(f.calls, region)
	if f.failed == region {
		return nil, errors.New("private provider detail")
	}
	return f.inventory[region], nil
}

func previewTestDB(t *testing.T) {
	t.Helper()
	dir := t.TempDir()
	t.Setenv("XUI_DB_FOLDER", dir)
	dbtest.InitDB(t, filepath.Join(dir, "x-ui.db"))
}

func previewTestNode(t *testing.T, region, name, state string) int {
	t.Helper()
	db := database.GetDB()
	node := model.Node{Name: name, Address: name + ".example.test", Port: 443, Enable: true}
	if err := db.Create(&node).Error; err != nil {
		t.Fatal(err)
	}
	managed := model.LightsailManagedNode{
		AccountID: previewTestAccount, ProfileName: previewTestProfile, Region: region,
		InstanceName: name, NodeID: node.Id, State: state,
	}
	if err := db.Create(&managed).Error; err != nil {
		t.Fatal(err)
	}
	return node.Id
}

func previewTestInstance(name, state string, created int64) awsread.Instance {
	return awsread.Instance{
		Name: name, State: state, CreatedAt: time.Unix(created, 0),
		Tags: map[string]string{
			lightsail.ManagedByTag:   lightsail.ManagedByValue,
			lightsail.ProjectTag:     lightsail.ProjectValue,
			lightsail.AccountIDTag:   previewTestAccount,
			lightsail.ProfileNameTag: previewTestProfile,
		},
	}
}

func TestPreviewLightsailClassifiesInventoryAndShowsSharedClientImpact(t *testing.T) {
	previewTestDB(t)
	oldID := previewTestNode(t, "ap-southeast-1", "old", registry.ManagedNodeReady)
	newID := previewTestNode(t, "ap-southeast-1", "new", registry.ManagedNodeReady)
	previewTestNode(t, "eu-west-1", "retired", registry.ManagedNodeReady)
	previewTestNode(t, "us-east-1", "waiting", registry.ManagedNodeProvisioning)
	previewTestNode(t, "us-east-1", "stopped", registry.ManagedNodeReady)

	db := database.GetDB()
	current := model.Inbound{Tag: "preview-candidate", NodeID: &newID}
	other := model.Inbound{Tag: "preview-surviving", NodeID: &oldID}
	if err := db.Create(&current).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Create(&other).Error; err != nil {
		t.Fatal(err)
	}
	bindings := []model.ClientInbound{
		{ClientId: 10, InboundId: current.Id},
		{ClientId: 10, InboundId: other.Id},
		{ClientId: 25, InboundId: current.Id},
	}
	if err := db.Create(&bindings).Error; err != nil {
		t.Fatal(err)
	}

	reader := &fakePreviewReader{account: previewTestAccount, inventory: map[string][]awsread.Instance{
		"ap-southeast-1": {
			previewTestInstance("old", "running", 1),
			previewTestInstance("new", "running", 2),
			{Name: "manual", State: "running"},
		},
		"eu-west-1": {previewTestInstance("retired", "running", 3)},
		"us-east-1": {
			previewTestInstance("waiting", "pending", 4),
			previewTestInstance("stopped", "stopped", 5),
		},
	}}
	targets := `[
		{"region":"ap-southeast-1","availabilityZone":"ap-southeast-1a","bundleId":"small","blueprintId":"ubuntu","targetCount":1},
		{"region":"us-east-1","availabilityZone":"us-east-1a","bundleId":"small","blueprintId":"ubuntu","targetCount":4}
	]`
	got, err := PreviewLightsail(t.Context(), previewTestProfile, previewTestAccount, targets, reader)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(reader.calls, []string{"ap-southeast-1", "eu-west-1", "us-east-1"}) || len(got.Regions) != 3 {
		t.Fatalf("requested regions = %v; results = %d", reader.calls, len(got.Regions))
	}
	scaleDown, retired, scaleUp := got.Regions[0], got.Regions[1], got.Regions[2]
	if scaleDown.Total != 3 || scaleDown.Ready != 2 || scaleDown.Unmanaged != 1 || scaleDown.Unverified != 0 {
		t.Fatalf("inventory counts = %+v", scaleDown)
	}
	if got := scaleDown.DeleteCandidates; len(got) != 1 || got[0].Name != "new" || got[0].NodeID != newID || got[0].AffectedClients != 2 || got[0].SharedClients != 1 {
		t.Fatalf("deletion impact = %+v", got)
	}
	if retired.TargetCount != nil || retired.Ready != 1 || retired.CreateCount != 0 || len(retired.DeleteCandidates) != 0 {
		t.Fatalf("retired region = %+v", retired)
	}
	if scaleUp.Pending != 1 || scaleUp.Unavailable != 1 || scaleUp.CreateCount != 2 {
		t.Fatalf("scale-up preview = %+v", scaleUp)
	}
}

func TestPreviewLightsailFailsClosedWithIncompleteOrUnverifiedInventory(t *testing.T) {
	previewTestDB(t)
	previewTestNode(t, "ap-southeast-1", "not-found", registry.ManagedNodeReady)
	reader := &fakePreviewReader{account: previewTestAccount, failed: "us-east-1", inventory: map[string][]awsread.Instance{
		"ap-southeast-1": {previewTestInstance("tag-only", "running", 1)},
	}}
	targets := `[
		{"region":"ap-southeast-1","availabilityZone":"ap-southeast-1a","bundleId":"small","blueprintId":"ubuntu","targetCount":2},
		{"region":"eu-west-1","availabilityZone":"eu-west-1a","bundleId":"small","blueprintId":"ubuntu","targetCount":2},
		{"region":"us-east-1","availabilityZone":"us-east-1a","bundleId":"small","blueprintId":"ubuntu","targetCount":2}
	]`
	preview, err := PreviewLightsail(t.Context(), previewTestProfile, previewTestAccount, targets, reader)
	if err != nil {
		t.Fatal(err)
	}
	if len(preview.Regions) != 3 {
		t.Fatalf("got %d regions", len(preview.Regions))
	}
	mismatch, incomplete, failed := preview.Regions[0], preview.Regions[1], preview.Regions[2]
	if mismatch.Total != 1 || mismatch.Unverified != 1 || mismatch.Missing != 1 || mismatch.Ready != 0 ||
		!strings.Contains(strings.Join(mismatch.BlockReasons, ","), "unverified_ownership") ||
		!strings.Contains(strings.Join(mismatch.BlockReasons, ","), "missing_managed_instances") {
		t.Fatalf("ownership preview = %+v", mismatch)
	}
	if !reflect.DeepEqual(incomplete.BlockReasons, []string{"incomplete_inventory"}) ||
		!reflect.DeepEqual(failed.BlockReasons, []string{"inventory_unavailable"}) {
		t.Fatalf("inventory reasons = %v / %v", incomplete.BlockReasons, failed.BlockReasons)
	}
	for _, region := range preview.Regions {
		if region.CreateCount != 0 || len(region.DeleteCandidates) != 0 {
			t.Fatalf("partial data produced a suggestion: %+v", region)
		}
	}
}

func TestPreviewLightsailBlocksOnPartialOrMismatchedOwnershipTags(t *testing.T) {
	previewTestDB(t)
	partial := previewTestInstance("partial-owner", "running", 1)
	partial.Tags = map[string]string{lightsail.ProfileNameTag: ""}
	differentAccount := previewTestInstance("different-account", "running", 2)
	differentAccount.Tags[lightsail.AccountIDTag] = "999999999999"
	manual := previewTestInstance("manual-instance", "running", 3)
	manual.Tags = map[string]string{"environment": "test"}
	reader := &fakePreviewReader{account: previewTestAccount, inventory: map[string][]awsread.Instance{
		"ap-southeast-1": {partial, differentAccount, manual},
	}}
	targets := `[{"region":"ap-southeast-1","availabilityZone":"ap-southeast-1a","bundleId":"small","blueprintId":"ubuntu","targetCount":2}]`

	preview, err := PreviewLightsail(t.Context(), previewTestProfile, previewTestAccount, targets, reader)
	if err != nil {
		t.Fatal(err)
	}
	if len(preview.Regions) != 1 {
		t.Fatalf("got %d regions", len(preview.Regions))
	}
	row := preview.Regions[0]
	if row.Unverified != 2 || row.Unmanaged != 1 || row.Ready != 0 ||
		row.CreateCount != 0 || len(row.DeleteCandidates) != 0 ||
		!reflect.DeepEqual(row.BlockReasons, []string{"unverified_ownership"}) {
		t.Fatalf("ownership preview = %+v", row)
	}
}

func TestPreviewLightsailZeroTargetWaitsForPendingNodesBeforePlanningDeletion(t *testing.T) {
	previewTestDB(t)
	previewTestNode(t, "us-east-1", "ready-old", registry.ManagedNodeReady)
	previewTestNode(t, "us-east-1", "ready-new", registry.ManagedNodeReady)
	inventory := []awsread.Instance{
		previewTestInstance("ready-old", "running", 1),
		previewTestInstance("ready-new", "pending", 2),
	}
	reader := &fakePreviewReader{account: previewTestAccount, inventory: map[string][]awsread.Instance{
		"us-east-1": inventory,
	}}
	targets := `[{"region":"us-east-1","bundleId":"small","blueprintId":"ubuntu","targetCount":0}]`
	result, err := PreviewLightsail(t.Context(), previewTestProfile, previewTestAccount, targets, reader)
	if err != nil {
		t.Fatal(err)
	}
	row := result.Regions[0]
	if row.TargetCount == nil || *row.TargetCount != 0 || row.Pending != 1 ||
		len(row.DeleteCandidates) != 0 || !reflect.DeepEqual(row.BlockReasons, []string{"unstable_capacity"}) {
		t.Fatalf("pending scale-down preview = %+v", row)
	}

	inventory[1].State = "running"
	result, err = PreviewLightsail(t.Context(), previewTestProfile, previewTestAccount, targets, reader)
	if err != nil {
		t.Fatal(err)
	}
	row = result.Regions[0]
	if len(row.DeleteCandidates) != 2 || row.DeleteCandidates[0].Name != "ready-new" ||
		row.DeleteCandidates[1].Name != "ready-old" || len(row.BlockReasons) != 0 {
		t.Fatalf("explicit zero target preview = %+v", row)
	}
}
