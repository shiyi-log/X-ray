package awsread

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	lightsailtypes "github.com/aws/aws-sdk-go-v2/service/lightsail/types"
	lightsailconfig "github.com/mhsanaei/3x-ui/v3/internal/lightsail"
)

type instancePage struct {
	instances []Instance
	next      string
	err       error
}

type fakeAPI struct {
	accountID  string
	regions    []Region
	zones      []string
	bundles    []Bundle
	blueprints []Blueprint
	err        error
	calls      []string
	pages      map[string]instancePage
}

func (f *fakeAPI) CallerIdentity(context.Context) (string, error) {
	f.calls = append(f.calls, "identity")
	return f.accountID, f.err
}
func (f *fakeAPI) Regions(context.Context) ([]Region, error) {
	f.calls = append(f.calls, "regions")
	return f.regions, f.err
}
func (f *fakeAPI) AvailabilityZones(context.Context, string) ([]string, error) {
	f.calls = append(f.calls, "zones")
	return f.zones, f.err
}
func (f *fakeAPI) Bundles(context.Context, string) ([]Bundle, error) {
	f.calls = append(f.calls, "bundles")
	return f.bundles, f.err
}
func (f *fakeAPI) Blueprints(context.Context, string) ([]Blueprint, error) {
	f.calls = append(f.calls, "blueprints")
	return f.blueprints, f.err
}

func (f *fakeAPI) ListInstances(_ context.Context, region, token string) ([]Instance, string, error) {
	f.calls = append(f.calls, "inventory:"+region+":"+token)
	page := f.pages[token]
	return page.instances, page.next, page.err
}

func TestReadOnlyCatalogReturnsSafeIdentityAndRegionalChoices(t *testing.T) {
	fake := &fakeAPI{
		accountID:  "123456789012",
		regions:    []Region{{Name: "ap-southeast-1", DisplayName: "Singapore"}},
		zones:      []string{"ap-southeast-1a", "ap-southeast-1b"},
		bundles:    []Bundle{{ID: "small_3_0", Name: "Small", Price: 12.0, CPUCount: 2, RAMSizeGB: 2, DiskSizeGB: 60, TransferGB: 3000}},
		blueprints: []Blueprint{{ID: "ubuntu_24_04", Name: "Ubuntu 24.04 LTS", Version: "24.04", Platform: "LINUX_UNIX"}},
	}
	client := New(fake)

	identity, err := client.Identity(context.Background())
	if err != nil || identity.AccountID != "123456789012" {
		t.Fatalf("Identity() = %+v, %v", identity, err)
	}
	regions, err := client.Regions(context.Background())
	if err != nil || !reflect.DeepEqual(regions, fake.regions) {
		t.Fatalf("Regions() = %+v, %v", regions, err)
	}
	bundles, err := client.Bundles(context.Background(), "ap-southeast-1")
	if err != nil || !reflect.DeepEqual(bundles, fake.bundles) {
		t.Fatalf("Bundles() = %+v, %v", bundles, err)
	}
	blueprints, err := client.Blueprints(context.Background(), "ap-southeast-1")
	if err != nil || !reflect.DeepEqual(blueprints, fake.blueprints) {
		t.Fatalf("Blueprints() = %+v, %v", blueprints, err)
	}
	zones, err := client.AvailabilityZones(context.Background(), "ap-southeast-1")
	if err != nil || !reflect.DeepEqual(zones, fake.zones) {
		t.Fatalf("AvailabilityZones() = %v, %v", zones, err)
	}
	if !reflect.DeepEqual(fake.calls, []string{"identity", "regions", "bundles", "blueprints", "zones"}) {
		t.Fatalf("API calls = %v", fake.calls)
	}
}

func TestClientSanitizesSDKErrors(t *testing.T) {
	fake := &fakeAPI{err: errors.New("request failed using secret access key AKIAEXAMPLE")}
	client := New(fake)
	checks := []struct {
		name string
		run  func() error
	}{
		{name: "identity", run: func() error { _, err := client.Identity(context.Background()); return err }},
		{name: "regions", run: func() error { _, err := client.Regions(context.Background()); return err }},
		{name: "bundles", run: func() error { _, err := client.Bundles(context.Background(), "us-east-1"); return err }},
		{name: "blueprints", run: func() error { _, err := client.Blueprints(context.Background(), "us-east-1"); return err }},
	}
	for _, check := range checks {
		t.Run(check.name, func(t *testing.T) {
			err := check.run()
			if err == nil || strings.Contains(err.Error(), "AKIAEXAMPLE") {
				t.Fatalf("%s error leaked SDK detail: %v", check.name, err)
			}
		})
	}
}

func TestClientRejectsInvalidIdentityAndRegionBeforeCallingAPI(t *testing.T) {
	fake := &fakeAPI{accountID: "not-an-account-id"}
	client := New(fake)
	if _, err := client.Identity(context.Background()); err == nil {
		t.Fatal("Identity accepted an invalid account ID")
	}
	if _, err := client.Bundles(context.Background(), "invalid region"); err == nil {
		t.Fatal("Bundles accepted an invalid region")
	}
	if _, err := client.Blueprints(context.Background(), "invalid region"); err == nil {
		t.Fatal("Blueprints accepted an invalid region")
	}
	if !reflect.DeepEqual(fake.calls, []string{"identity"}) {
		t.Fatalf("API calls = %v, invalid regions must not call AWS", fake.calls)
	}
}

func TestMapAvailabilityZonesUsesInstanceZones(t *testing.T) {
	region := lightsailtypes.Region{
		AvailabilityZones:                   []lightsailtypes.AvailabilityZone{{ZoneName: aws.String("us-east-1b")}, {ZoneName: aws.String("us-east-1a")}},
		RelationalDatabaseAvailabilityZones: []lightsailtypes.AvailabilityZone{{ZoneName: aws.String("us-east-1c")}},
	}
	want := []string{"us-east-1a", "us-east-1b"}
	if got := mapAvailabilityZones(region); !reflect.DeepEqual(got, want) {
		t.Fatalf("mapAvailabilityZones() = %v, want %v", got, want)
	}
}

func TestAvailabilityZonesFailsClosedOnEmptyOrMalformedCatalog(t *testing.T) {
	cases := []struct {
		name  string
		zones []string
	}{
		{name: "empty"},
		{name: "malformed", zones: []string{"us-east-1a-unverified"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			client := New(&fakeAPI{zones: tc.zones})
			if zones, err := client.AvailabilityZones(context.Background(), "us-east-1"); err == nil {
				t.Fatalf("AvailabilityZones() = %v, want a catalog error", zones)
			}
		})
	}
}

func TestListInstancesReadEveryPage(t *testing.T) {
	created := time.Date(2026, time.December, 10, 8, 0, 0, 0, time.UTC)
	first := Instance{Name: "xray-node-a", State: "running", CreatedAt: created}
	second := Instance{
		Name: "xray-node-b", State: "pending", CreatedAt: created.Add(time.Minute),
		Tags: map[string]string{lightsailconfig.ManagedByTag: lightsailconfig.ManagedByValue},
	}
	fake := &fakeAPI{pages: map[string]instancePage{
		"":       {instances: []Instance{first}, next: "page-2"},
		"page-2": {instances: []Instance{second}},
	}}

	got, err := New(fake).ListInstances(context.Background(), "ap-southeast-1")
	if err != nil || !reflect.DeepEqual(got, []Instance{first, second}) {
		t.Fatalf("ListInstances() = %v, %v, want both pages", got, err)
	}
	wantCalls := []string{"inventory:ap-southeast-1:", "inventory:ap-southeast-1:page-2"}
	if !reflect.DeepEqual(fake.calls, wantCalls) {
		t.Fatalf("API calls = %v, want %v", fake.calls, wantCalls)
	}
}

func TestListInstancesRejectsIncompleteOrInvalidInventory(t *testing.T) {
	created := time.Date(2026, time.December, 10, 8, 0, 0, 0, time.UTC)
	first := Instance{Name: "node-a", CreatedAt: created}
	for _, tc := range []struct {
		name string
		page instancePage
	}{
		{name: "provider error", page: instancePage{err: errors.New("sensitive provider detail")}},
		{name: "repeated token", page: instancePage{next: "page-2"}},
		{name: "duplicate name", page: instancePage{instances: []Instance{first}}},
		{name: "missing name", page: instancePage{instances: []Instance{{CreatedAt: created}}}},
		{name: "missing creation time", page: instancePage{instances: []Instance{{Name: "node-b"}}}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			fake := &fakeAPI{pages: map[string]instancePage{
				"":       {instances: []Instance{first}, next: "page-2"},
				"page-2": tc.page,
			}}

			got, err := New(fake).ListInstances(context.Background(), "ap-southeast-1")
			if err == nil || got != nil {
				t.Fatalf("ListInstances() = %v, %v, want no partial inventory", got, err)
			}
			if strings.Contains(err.Error(), "sensitive provider detail") {
				t.Fatalf("ListInstances leaked SDK detail: %v", err)
			}
			if len(fake.calls) != 2 {
				t.Fatalf("ListInstances made %d calls, want 2", len(fake.calls))
			}
		})
	}
}

func TestListInstancesHonorsCancellationAndRegion(t *testing.T) {
	fake := &fakeAPI{}
	client := New(fake)
	if _, err := client.ListInstances(context.Background(), "invalid region"); err == nil {
		t.Fatal("ListInstances accepted an invalid region")
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := client.ListInstances(ctx, "ap-southeast-1"); !errors.Is(err, context.Canceled) {
		t.Fatalf("ListInstances error = %v, want context.Canceled", err)
	}
	if len(fake.calls) != 0 {
		t.Fatalf("ListInstances called AWS despite invalid region or cancellation: %v", fake.calls)
	}
}

func TestMapInventoryInstanceKeepsOnlyOwnershipTags(t *testing.T) {
	created := time.Date(2026, time.December, 10, 8, 0, 0, 0, time.UTC)
	value := lightsailtypes.Instance{
		Name: aws.String("node-a"), CreatedAt: &created,
		State:    &lightsailtypes.InstanceState{Name: aws.String("running")},
		Location: &lightsailtypes.ResourceLocation{RegionName: "ap-southeast-1"},
		Tags: []lightsailtypes.Tag{
			{Key: aws.String(lightsailconfig.ManagedByTag), Value: aws.String(lightsailconfig.ManagedByValue)},
			{Key: aws.String("custom-tag"), Value: aws.String("provider metadata")},
		},
	}
	want := Instance{
		Name: "node-a", State: "running", CreatedAt: created,
		Tags: map[string]string{lightsailconfig.ManagedByTag: lightsailconfig.ManagedByValue},
	}
	got, err := mapInventoryInstance(value, "ap-southeast-1")
	if err != nil || !reflect.DeepEqual(got, want) {
		t.Fatalf("mapInventoryInstance() = %v, %v, want %v", got, err, want)
	}
	if _, err := mapInventoryInstance(value, "ap-southeast-2"); err == nil {
		t.Fatal("mapInventoryInstance accepted an instance from another region")
	}
	value.Tags = append(value.Tags, value.Tags[0])
	if _, err := mapInventoryInstance(value, "ap-southeast-1"); err == nil {
		t.Fatal("mapInventoryInstance accepted ambiguous ownership tags")
	}
}

type inventoryTransport func(*http.Request) (*http.Response, error)

func (transport inventoryTransport) RoundTrip(request *http.Request) (*http.Response, error) {
	return transport(request)
}

func TestSDKInventoryUsesRegionalGetInstancesAndFollowsNextToken(t *testing.T) {
	var seenTokens []string
	transport := inventoryTransport(func(request *http.Request) (*http.Response, error) {
		if request.URL.Host != "lightsail.ap-southeast-1.amazonaws.com" ||
			request.Header.Get("X-Amz-Target") != "Lightsail_20161128.GetInstances" {
			t.Errorf("SDK sent request to %q with target %q", request.URL.Host, request.Header.Get("X-Amz-Target"))
		}
		var input struct {
			PageToken string `json:"pageToken"`
		}
		if err := json.NewDecoder(request.Body).Decode(&input); err != nil {
			return nil, err
		}
		seenTokens = append(seenTokens, input.PageToken)
		var payload string
		switch input.PageToken {
		case "":
			payload = `{"instances":[{"name":"manual_node","createdAt":1796889600,"state":{"name":"stopped"}}],"nextPageToken":"page-2"}`
		case "page-2":
			payload = `{"instances":[{"name":"managed-node","createdAt":1796889660,"location":{"regionName":"ap-southeast-1"},"state":{"name":"running"},"tags":[{"key":"xray-managed-by","value":"xray-node-pool"}]}]}`
		default:
			t.Errorf("SDK used unexpected page token %q", input.PageToken)
			return nil, errors.New("unexpected test page")
		}
		return &http.Response{
			StatusCode: http.StatusOK,
			Header:     http.Header{"Content-Type": {"application/x-amz-json-1.1"}},
			Body:       io.NopCloser(strings.NewReader(payload)),
		}, nil
	})
	client := New(&sdkAPI{config: aws.Config{
		Region: "us-east-1", Credentials: aws.AnonymousCredentials{},
		HTTPClient: &http.Client{Transport: transport},
	}})

	instances, err := client.ListInstances(context.Background(), "ap-southeast-1")
	if err != nil {
		t.Fatalf("ListInstances: %v", err)
	}
	if want := []string{"", "page-2"}; !reflect.DeepEqual(seenTokens, want) {
		t.Fatalf("page tokens = %v, want %v", seenTokens, want)
	}
	if len(instances) != 2 || instances[0].Name != "manual_node" || instances[0].State != "stopped" ||
		instances[1].Name != "managed-node" || instances[1].State != "running" ||
		instances[1].Tags[lightsailconfig.ManagedByTag] != lightsailconfig.ManagedByValue {
		t.Fatalf("ListInstances returned an unexpected inventory: %+v", instances)
	}
}
