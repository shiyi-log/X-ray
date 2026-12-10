package service

import (
	"testing"

	"github.com/mhsanaei/3x-ui/v3/internal/database"
	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/web/runtime"
)

func TestLightsailScaleInPausesOrdinaryTrafficMergeAfterDrain(t *testing.T) {
	setupBulkDB(t)
	nodeID, _ := setupNodeRuntime(t)
	first := nodeInbound(t, nodeID, 31901, nil)
	second := nodeInbound(t, nodeID, 31902, nil)
	db := database.GetDB()
	managed := model.LightsailManagedNode{
		AccountID: "123456789012", ProfileName: "test-profile", Region: "us-east-1",
		InstanceName: "test-retiring-node", NodeID: nodeID, State: "cleanup_pending",
	}
	if err := db.Create(&managed).Error; err != nil {
		t.Fatal(err)
	}
	intent := model.LightsailCleanupIntent{
		IdempotencyKey: "test-scale-in-fence", ManagedNodeID: managed.Id, NodeID: nodeID,
		AccountID: managed.AccountID, ProfileName: managed.ProfileName, Region: managed.Region,
		InstanceName: managed.InstanceName, Phase: "prepared",
		InboundIDs: []int{first.Id, second.Id}, ClientIDs: []int{},
	}
	if err := db.Create(&intent).Error; err != nil {
		t.Fatal(err)
	}
	// 模拟摘流事务已提交，随后到达的是只包含一个入站的旧快照。
	if err := db.Model(&intent).Updates(map[string]any{
		"phase": "drained", "cloud_resource_id": "test-instance-id",
	}).Error; err != nil {
		t.Fatal(err)
	}
	snap := &runtime.TrafficSnapshot{Inbounds: []*model.Inbound{{
		Tag: second.Tag, Port: second.Port, Protocol: second.Protocol, Enable: true, Settings: second.Settings,
	}}}
	if changed, err := (&InboundService{}).SetRemoteTraffic(nodeID, snap, false, false); err != nil || changed {
		t.Fatalf("ordinary merge during scale-in: changed=%v err=%v", changed, err)
	}
	var count int64
	if err := db.Model(&model.Inbound{}).Where("node_id = ?", nodeID).Count(&count).Error; err != nil || count != 2 {
		t.Fatalf("drained node inbounds=%d, err=%v, want 2", count, err)
	}
}
