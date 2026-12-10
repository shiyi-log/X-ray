package controller

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/mhsanaei/3x-ui/v3/internal/database"
	"github.com/mhsanaei/3x-ui/v3/internal/database/dbtest"
	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/awsread"
	"github.com/mhsanaei/3x-ui/v3/internal/util/crypto"
	"github.com/mhsanaei/3x-ui/v3/internal/web/service"
)

type fakeLightsailReader struct {
	identity        awsread.Identity
	regions         []awsread.Region
	zones           []string
	bundles         []awsread.Bundle
	images          []awsread.Blueprint
	err             error
	instances       map[string][]awsread.Instance
	inventoryErrors map[string]error
	listed          []string
}

func (f *fakeLightsailReader) Identity(context.Context) (awsread.Identity, error) {
	return f.identity, f.err
}
func (f *fakeLightsailReader) Regions(context.Context) ([]awsread.Region, error) {
	return f.regions, f.err
}
func (f *fakeLightsailReader) AvailabilityZones(context.Context, string) ([]string, error) {
	return f.zones, f.err
}
func (f *fakeLightsailReader) Bundles(context.Context, string) ([]awsread.Bundle, error) {
	return f.bundles, f.err
}
func (f *fakeLightsailReader) Blueprints(context.Context, string) ([]awsread.Blueprint, error) {
	return f.images, f.err
}
func (f *fakeLightsailReader) ListInstances(_ context.Context, region string) ([]awsread.Instance, error) {
	f.listed = append(f.listed, region)
	return f.instances[region], f.inventoryErrors[region]
}

func TestLightsailReadRoutesUseSavedNamedProfileAndSanitizeErrors(t *testing.T) {
	t.Setenv("XUI_DB_FOLDER", t.TempDir())
	dbtest.InitDB(t, filepath.Join(t.TempDir(), "x-ui.db"))
	settings := service.SettingService{}
	all, err := settings.GetAllSetting()
	if err != nil {
		t.Fatalf("read settings: %v", err)
	}
	all.LightsailProfileName = "panel-node-pool"
	if err := settings.UpdateAllSetting(all, service.SecretClears{}); err != nil {
		t.Fatalf("save profile name: %v", err)
	}

	gin.SetMode(gin.TestMode)
	router := gin.New()
	controller := NewSettingController(router.Group("/panel/api"))
	fake := &fakeLightsailReader{
		identity: awsread.Identity{AccountID: "123456789012"},
		regions:  []awsread.Region{{Name: "ap-southeast-1", DisplayName: "Singapore"}},
		zones:    []string{"ap-southeast-1a", "ap-southeast-1b"},
		bundles:  []awsread.Bundle{{ID: "small_3_0", Name: "Small", Price: 12}},
		images:   []awsread.Blueprint{{ID: "ubuntu_24_04", Name: "Ubuntu 24.04 LTS"}},
	}
	var selectedProfile string
	controller.lightsailReaderFactory = func(_ context.Context, profile string) (lightsailReader, error) {
		selectedProfile = profile
		return fake, nil
	}

	post := func(path, body string) *httptest.ResponseRecorder {
		t.Helper()
		req := httptest.NewRequest(http.MethodPost, path, strings.NewReader(body))
		req.Header.Set("Content-Type", "application/json")
		resp := httptest.NewRecorder()
		router.ServeHTTP(resp, req)
		return resp
	}

	verify := post("/panel/api/setting/lightsail/verifyProfile", "{\"profileName\":\"panel-node-pool\"}")
	if verify.Code != http.StatusOK || !strings.Contains(verify.Body.String(), "123456789012") {
		t.Fatalf("verify response = %d %s", verify.Code, verify.Body.String())
	}
	if selectedProfile != "panel-node-pool" {
		t.Fatalf("selected profile = %q, want the saved named profile", selectedProfile)
	}

	regions := post("/panel/api/setting/lightsail/regions", "{\"profileName\":\"panel-node-pool\"}")
	if regions.Code != http.StatusOK || !strings.Contains(regions.Body.String(), "ap-southeast-1") {
		t.Fatalf("regions response = %d %s", regions.Code, regions.Body.String())
	}
	zones := post("/panel/api/setting/lightsail/zones", "{\"profileName\":\"panel-node-pool\",\"region\":\"ap-southeast-1\"}")
	if zones.Code != http.StatusOK || !strings.Contains(zones.Body.String(), "ap-southeast-1b") {
		t.Fatalf("availability zones response = %d %s", zones.Code, zones.Body.String())
	}
	catalog := post("/panel/api/setting/lightsail/catalog", "{\"profileName\":\"panel-node-pool\",\"region\":\"ap-southeast-1\"}")
	if catalog.Code != http.StatusOK || !strings.Contains(catalog.Body.String(), "small_3_0") || !strings.Contains(catalog.Body.String(), "ubuntu_24_04") {
		t.Fatalf("catalog response = %d %s", catalog.Code, catalog.Body.String())
	}

	fake.err = errors.New("secret-bearing-provider-response")
	failed := post("/panel/api/setting/lightsail/verifyProfile", "{\"profileName\":\"panel-node-pool\"}")
	if failed.Code != http.StatusOK || strings.Contains(failed.Body.String(), "secret-bearing-provider-response") {
		t.Fatalf("provider detail was leaked: %d %s", failed.Code, failed.Body.String())
	}
	var envelope map[string]any
	if err := json.Unmarshal(failed.Body.Bytes(), &envelope); err != nil {
		t.Fatalf("decode sanitized error: %v", err)
	}
	if success, _ := envelope["success"].(bool); success {
		t.Fatal("failed identity lookup was marked successful")
	}
}

func TestLightsailPreviewUsesSavedSettingsAndRegisteredInventory(t *testing.T) {
	const profile = "panel-node-pool"
	const account = "123456789012"
	const previewPath = "/panel/api/setting/lightsail/preview"
	const targets = `[
		{"region":"ap-southeast-1","availabilityZone":"ap-southeast-1a","bundleId":"small_3_0","blueprintId":"ubuntu_24_04","targetCount":3},
		{"region":"us-east-1","bundleId":"small_3_0","blueprintId":"ubuntu_24_04","targetCount":0},
		{"region":"eu-west-1","bundleId":"small_3_0","blueprintId":"ubuntu_24_04","targetCount":1}
	]`

	router, api := newAPIAuthTestEngine(t)
	controller := NewSettingController(router.Group("/panel/api", api.checkAPIAuth, api.enforceTokenScope))
	db := database.GetDB()
	for _, scope := range []string{model.ApiScopeAdmin, model.ApiScopeMonitor} {
		token := model.ApiToken{Name: scope, Token: crypto.HashTokenSHA256(scope), Enabled: true, Scope: scope}
		if err := db.Create(&token).Error; err != nil {
			t.Fatal(err)
		}
	}
	settings := service.SettingService{}
	saved, err := settings.GetAllSetting()
	if err != nil {
		t.Fatal(err)
	}
	saved.LightsailProfileName = profile
	saved.LightsailAccountID = account
	saved.LightsailRegionTargets = targets
	saved.LightsailScaleEnabled = true
	encoded, err := json.Marshal(saved)
	if err != nil {
		t.Fatal(err)
	}
	updateReq := httptest.NewRequest(http.MethodPost, "/panel/api/setting/update", bytes.NewReader(encoded))
	updateReq.Header.Set("Content-Type", "application/json")
	updateReq.Header.Set("Authorization", "Bearer "+model.ApiScopeAdmin)
	updateResponse := httptest.NewRecorder()
	router.ServeHTTP(updateResponse, updateReq)
	var updateBody struct{ Success bool }
	if updateResponse.Code != http.StatusOK || json.Unmarshal(updateResponse.Body.Bytes(), &updateBody) != nil || !updateBody.Success {
		t.Fatalf("save Lightsail configuration = %d %s", updateResponse.Code, updateResponse.Body.String())
	}
	before, err := settings.GetAllSetting()
	if err != nil {
		t.Fatal(err)
	}

	created := time.Date(2026, 12, 10, 10, 0, 0, 0, time.UTC)
	tags := func() map[string]string {
		return map[string]string{
			lightsail.ManagedByTag:   lightsail.ManagedByValue,
			lightsail.ProjectTag:     lightsail.ProjectValue,
			lightsail.AccountIDTag:   account,
			lightsail.ProfileNameTag: profile,
		}
	}
	fake := &fakeLightsailReader{
		identity: awsread.Identity{AccountID: account},
		instances: map[string][]awsread.Instance{
			"ap-southeast-1": {
				{Name: "serving-node", State: "running", CreatedAt: created, Tags: tags()},
				{Name: "starting-node", State: "pending", CreatedAt: created, Tags: tags()},
				{Name: "manual-instance", State: "running", CreatedAt: created},
			},
			"eu-west-1": {{Name: "stopped-node", State: "stopped", CreatedAt: created, Tags: tags()}},
			"us-east-1": {{Name: "scale-down-node", State: "running", CreatedAt: created, Tags: tags()}},
			"us-west-2": {{Name: "removed-target-node", State: "running", CreatedAt: created, Tags: tags()}},
		},
	}
	var factoryProfiles []string
	controller.lightsailReaderFactory = func(_ context.Context, name string) (lightsailReader, error) {
		factoryProfiles = append(factoryProfiles, name)
		return fake, nil
	}
	register := func(region, name, state string) model.LightsailManagedNode {
		t.Helper()
		node := model.Node{Name: name, Address: "192.0.2.10", Enable: true, Status: "online", XrayState: "running"}
		if err := db.Create(&node).Error; err != nil {
			t.Fatal(err)
		}
		row := model.LightsailManagedNode{AccountID: account, ProfileName: profile, Region: region, InstanceName: name, NodeID: node.Id, State: state}
		if err := db.Create(&row).Error; err != nil {
			t.Fatal(err)
		}
		return row
	}
	serving := register("ap-southeast-1", "serving-node", "ready")
	register("ap-southeast-1", "starting-node", "provisioning")
	register("eu-west-1", "stopped-node", "ready")
	deletion := register("us-east-1", "scale-down-node", "ready")
	register("us-west-2", "removed-target-node", "ready")
	servingInbound := model.Inbound{Tag: "serving-inbound", NodeID: &serving.NodeID}
	deletionInbound := model.Inbound{Tag: "scale-down-inbound", NodeID: &deletion.NodeID}
	for _, inbound := range []*model.Inbound{&servingInbound, &deletionInbound} {
		if err := db.Create(inbound).Error; err != nil {
			t.Fatal(err)
		}
	}
	client := model.ClientRecord{Email: "shared-client@example.test"}
	if err := db.Create(&client).Error; err != nil {
		t.Fatal(err)
	}
	for _, inboundID := range []int{servingInbound.Id, deletionInbound.Id} {
		if err := db.Create(&model.ClientInbound{ClientId: client.Id, InboundId: inboundID}).Error; err != nil {
			t.Fatal(err)
		}
	}

	get := func(scope string) *httptest.ResponseRecorder {
		t.Helper()
		req := httptest.NewRequest(http.MethodGet, previewPath+"?profileName=other-profile&accountId=999999999999", nil)
		req.Header.Set("X-Requested-With", "XMLHttpRequest")
		if scope != "" {
			req.Header.Set("Authorization", "Bearer "+scope)
		}
		resp := httptest.NewRecorder()
		router.ServeHTTP(resp, req)
		return resp
	}

	if resp := get(""); resp.Code != http.StatusUnauthorized {
		t.Fatalf("anonymous status = %d, want unauthorized", resp.Code)
	}
	if resp := get(model.ApiScopeMonitor); resp.Code != http.StatusForbidden || len(factoryProfiles) != 0 {
		t.Fatalf("monitor status = %d, provider profiles = %v", resp.Code, factoryProfiles)
	}
	type regionPreview struct {
		Region           string `json:"region"`
		TargetCount      *int   `json:"targetCount"`
		Total            int    `json:"total"`
		Ready            int    `json:"ready"`
		Pending          int    `json:"pending"`
		Unavailable      int    `json:"unavailable"`
		Unmanaged        int    `json:"unmanaged"`
		CreateCount      int    `json:"createCount"`
		DeleteCandidates []struct {
			NodeID          int `json:"nodeId"`
			AffectedClients int `json:"affectedClients"`
			SharedClients   int `json:"sharedClients"`
		} `json:"deleteCandidates"`
		BlockReasons []string `json:"blockReasons"`
	}
	decode := func(resp *httptest.ResponseRecorder) map[string]regionPreview {
		t.Helper()
		if resp.Header().Get("Cache-Control") != "no-store" {
			t.Fatal("authenticated Lightsail inventory response must not be cached")
		}
		var body struct {
			Success bool `json:"success"`
			Obj     struct {
				ProfileName string          `json:"profileName"`
				AccountID   string          `json:"accountId"`
				Regions     []regionPreview `json:"regions"`
			} `json:"obj"`
		}
		if resp.Code != http.StatusOK || json.Unmarshal(resp.Body.Bytes(), &body) != nil || !body.Success {
			t.Fatalf("want successful preview, got %d %s", resp.Code, resp.Body.String())
		}
		if body.Obj.ProfileName != profile || body.Obj.AccountID != account {
			t.Fatal("preview did not use the saved Profile and AWS account")
		}
		regions := make(map[string]regionPreview)
		for _, region := range body.Obj.Regions {
			regions[region.Region] = region
		}
		return regions
	}

	regions := decode(get(model.ApiScopeAdmin))
	if !reflect.DeepEqual(factoryProfiles, []string{profile}) || len(regions) != 4 {
		t.Fatalf("provider profiles = %v, preview regions = %d", factoryProfiles, len(regions))
	}
	sg := regions["ap-southeast-1"]
	if sg.TargetCount == nil || *sg.TargetCount != 3 || sg.Total != 3 || sg.Ready != 1 || sg.Pending != 1 || sg.Unmanaged != 1 || sg.CreateCount != 1 {
		t.Fatalf("unexpected inventory and create suggestion: %+v", sg)
	}
	if regions["eu-west-1"].Unavailable != 1 {
		t.Fatal("stopped registered instance was not reported as unavailable")
	}
	removed := regions["us-west-2"]
	if removed.TargetCount != nil || removed.Ready != 1 || len(removed.DeleteCandidates) != 0 {
		t.Fatalf("removing a configured region was interpreted as a target of zero: %+v", removed)
	}
	reduced := regions["us-east-1"]
	if reduced.TargetCount == nil || *reduced.TargetCount != 0 || len(reduced.DeleteCandidates) != 1 {
		t.Fatalf("target zero should show the known instance as a candidate: %+v", reduced)
	}
	candidate := reduced.DeleteCandidates[0]
	if candidate.NodeID != deletion.NodeID || candidate.AffectedClients != 1 || candidate.SharedClients != 1 {
		t.Fatalf("unexpected delete impact: %+v", candidate)
	}

	fake.inventoryErrors = map[string]error{"ap-southeast-1": errors.New("redact-this-provider-detail")}
	failed := get(model.ApiScopeAdmin)
	if strings.Contains(failed.Body.String(), "redact-this-provider-detail") {
		t.Fatal("preview included raw inventory error detail")
	}
	degraded := decode(failed)
	if !reflect.DeepEqual(degraded["ap-southeast-1"].BlockReasons, []string{"inventory_unavailable"}) {
		t.Fatalf("inventory failure did not block the region: %+v", degraded["ap-southeast-1"])
	}
	for region, row := range degraded {
		if row.CreateCount != 0 || len(row.DeleteCandidates) != 0 {
			t.Fatalf("incomplete inventory still suggested an action for %s", region)
		}
	}

	fake.identity.AccountID = "999999999999"
	listedCount := len(fake.listed)
	mismatch := get(model.ApiScopeAdmin)
	if mismatch.Code != http.StatusOK || !strings.Contains(mismatch.Body.String(), "does not match the saved account") || len(fake.listed) != listedCount {
		t.Fatalf("mismatched identity was not blocked before inventory: %d %s", mismatch.Code, mismatch.Body.String())
	}
	after, err := settings.GetAllSetting()
	if err != nil || !reflect.DeepEqual(before, after) || after.LightsailScaleEnabled {
		t.Fatal("read-only preview modified the saved settings")
	}
	var unchanged model.LightsailManagedNode
	if err := db.First(&unchanged, deletion.Id).Error; err != nil || !reflect.DeepEqual(unchanged, deletion) {
		t.Fatal("read-only preview changed the candidate's registry row")
	}
	var attachments int64
	if err := db.Model(&model.ClientInbound{}).Where("client_id = ?", client.Id).Count(&attachments).Error; err != nil || attachments != 2 {
		t.Fatal("read-only preview detached the shared client")
	}
}
