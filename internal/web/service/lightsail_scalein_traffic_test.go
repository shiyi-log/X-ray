package service

import (
	"errors"
	"testing"

	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/scalein"
	"github.com/mhsanaei/3x-ui/v3/internal/web/runtime"
	"github.com/mhsanaei/3x-ui/v3/internal/xray"
)

func TestLightsailTailRequiresVerifiedQuietSnapshot(t *testing.T) {
	for _, test := range []struct {
		name string
		snap *runtime.TrafficSnapshot
		want error
	}{
		{name: "absent", want: errLightsailTailSnapshot},
		{name: "online read missing", snap: &runtime.TrafficSnapshot{}, want: errLightsailTailSnapshot},
		{name: "flat quiet", snap: &runtime.TrafficSnapshot{OnlineEmails: []string{}}},
		{name: "tree quiet", snap: &runtime.TrafficSnapshot{OnlineTree: map[string][]string{}}},
		{name: "reported activity", snap: &runtime.TrafficSnapshot{OnlineTree: map[string][]string{"node": {"client@test"}}}, want: scalein.ErrTrafficActive},
		{name: "active inbound", snap: &runtime.TrafficSnapshot{OnlineEmails: []string{}, ActiveInboundTree: map[string][]string{"node": {"target-a"}}}, want: scalein.ErrTrafficActive},
	} {
		t.Run(test.name, func(t *testing.T) {
			if err := verifyLightsailQuietSnapshot(test.snap); !errors.Is(err, test.want) {
				t.Fatalf("quiet snapshot = %v, want %v", err, test.want)
			}
		})
	}
}

func TestLightsailTailCountersDeduplicateAndRejectIncompleteObservation(t *testing.T) {
	nodeID := 42
	attached := []model.Inbound{{Tag: "n42-target-a"}, {Tag: "target-b"}}
	first := &model.Inbound{Tag: "target-a", OriginNodeGuid: "retiring-node", ClientStats: []xray.ClientTraffic{{Email: "shared@test", Up: 5, Down: 9}}}
	second := &model.Inbound{Tag: "target-b", ClientStats: []xray.ClientTraffic{{Email: "shared@test", Up: 6, Down: 8}}}
	emails := map[string]struct{}{"shared@test": {}}
	got, err := lightsailTailCounters(nodeID, "retiring-node", attached, []*model.Inbound{first, second}, emails)
	if err != nil || len(got) != 1 || got["shared@test"].Up != 6 || got["shared@test"].Down != 9 {
		t.Fatalf("deduplicated counters = %+v, %v", got, err)
	}
	foreign := *second
	foreign.OriginNodeGuid = "different-node"
	missingCounter := *second
	missingCounter.ClientStats = []xray.ClientTraffic{{Email: "shared@test", Up: -1, Down: 8}}
	for _, test := range []struct {
		name     string
		reported []*model.Inbound
		emails   map[string]struct{}
	}{
		{name: "missing inbound", reported: []*model.Inbound{first}, emails: emails},
		{name: "foreign inbound", reported: []*model.Inbound{first, &foreign}, emails: emails},
		{name: "ambiguous duplicate tag", reported: []*model.Inbound{first, first, second}, emails: emails},
		{name: "missing client counter", reported: []*model.Inbound{first, second}, emails: map[string]struct{}{"shared@test": {}, "missing@test": {}}},
		{name: "invalid counter", reported: []*model.Inbound{first, &missingCounter}, emails: emails},
	} {
		t.Run(test.name, func(t *testing.T) {
			if _, err := lightsailTailCounters(nodeID, "retiring-node", attached, test.reported, test.emails); !errors.Is(err, errLightsailTailSnapshot) {
				t.Fatalf("incomplete counters = %v", err)
			}
		})
	}
}
