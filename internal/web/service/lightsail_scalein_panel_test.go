package service

import (
	"path/filepath"
	"testing"

	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/registry"
	"github.com/mhsanaei/3x-ui/v3/internal/xray"
	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

func TestLightsailScaleInPanelKeepsSharedAttribution(t *testing.T) {
	db, intent, target, survivor := newLightsailScaleInPanelFixture(t)
	panel := NewLightsailScaleInPanel(db, nil)
	client := model.ClientRecord{Email: "shared", SubID: "shared-sub", Enable: true}
	scaleInPanelCreate(t, db, &client)
	scaleInPanelCreate(t, db, &[]model.ClientInbound{
		{ClientId: client.Id, InboundId: target.Id},
		{ClientId: client.Id, InboundId: survivor.Id},
	})
	scaleInPanelCreate(t, db, &xray.ClientTraffic{Email: client.Email, InboundId: target.Id, Up: 70, Down: 90})
	scaleInPanelCreate(t, db, &[]model.NodeClientIp{
		{NodeGuid: "duplicate-guid", Email: client.Email},
		{NodeGuid: synthNodeGuid(intent.NodeID), Email: client.Email},
	})
	scaleInPanelCreate(t, db, &model.SubBalancer{Remark: "keep", InboundIds: []int{target.Id, survivor.Id}})

	if err := db.Transaction(func(tx *gorm.DB) error { return panel.Drain(tx, intent) }); err != nil {
		t.Fatal(err)
	}
	if err := panel.VerifyDrain(db, intent); err != nil {
		t.Fatal(err)
	}
	if err := db.First(&target, target.Id).Error; err != nil || !target.ExcludeFromSub || !target.Enable {
		t.Fatalf("retiring inbound after drain: %+v, %v", target, err)
	}
	if err := db.First(&survivor, survivor.Id).Error; err != nil || survivor.ExcludeFromSub || !survivor.Enable {
		t.Fatalf("surviving inbound after drain: %+v, %v", survivor, err)
	}
	if err := db.Transaction(func(tx *gorm.DB) error { return panel.Cleanup(tx, intent) }); err != nil {
		t.Fatal(err)
	}
	var sharedCount int64
	if err := db.Model(&model.ClientInbound{}).Where("client_id = ? AND inbound_id = ?", client.Id, survivor.Id).Count(&sharedCount).Error; err != nil || sharedCount != 1 {
		t.Fatalf("surviving client link count: %d, %v", sharedCount, err)
	}
	var traffic xray.ClientTraffic
	if err := db.Where("email = ?", client.Email).First(&traffic).Error; err != nil || traffic.InboundId != survivor.Id || traffic.Up != 70 || traffic.Down != 90 {
		t.Fatalf("shared traffic changed: %+v, %v", traffic, err)
	}
	var ips []model.NodeClientIp
	if err := db.Find(&ips).Error; err != nil || len(ips) != 1 || ips[0].NodeGuid != "duplicate-guid" {
		t.Fatalf("shared node attribution changed: %+v, %v", ips, err)
	}
	var balancer model.SubBalancer
	if err := db.First(&balancer).Error; err != nil || len(balancer.InboundIds) != 1 || balancer.InboundIds[0] != survivor.Id {
		t.Fatalf("surviving balancer member missing: %+v, %v", balancer, err)
	}
}

func TestLightsailScaleInPanelRefusesDrift(t *testing.T) {
	db, intent, target, survivor := newLightsailScaleInPanelFixture(t)
	panel := NewLightsailScaleInPanel(db, nil)
	// 摘流前发现其他节点的入站依赖目标节点，先保留现有订阅图。
	fallback := model.InboundFallback{MasterId: survivor.Id, ChildId: target.Id}
	scaleInPanelCreate(t, db, &fallback)
	if err := db.Transaction(func(tx *gorm.DB) error { return panel.Drain(tx, intent) }); err == nil {
		t.Fatal("drain accepted a fallback from a surviving inbound")
	}
	if err := db.Delete(&fallback).Error; err != nil {
		t.Fatal(err)
	}
	foreignReplica := model.LightsailInboundReplica{NodeID: *survivor.NodeID, SourceInboundID: target.Id, ReplicaInboundID: survivor.Id}
	scaleInPanelCreate(t, db, &foreignReplica)
	if err := db.Transaction(func(tx *gorm.DB) error { return panel.Drain(tx, intent) }); err == nil {
		t.Fatal("drain accepted a surviving replica tied to the retiring inbound")
	}
	if err := db.Delete(&foreignReplica).Error; err != nil {
		t.Fatal(err)
	}
	if err := db.Transaction(func(tx *gorm.DB) error { return panel.Drain(tx, intent) }); err != nil {
		t.Fatal(err)
	}
	if err := db.Model(&target).UpdateColumn("exclude_from_sub", false).Error; err != nil {
		t.Fatal(err)
	}
	if err := panel.VerifyDrain(db, intent); err == nil {
		t.Fatal("verification accepted an inbound re-exposed after drain")
	}
	unexpected := model.Inbound{NodeID: &intent.NodeID, Tag: "new-replica"}
	scaleInPanelCreate(t, db, &unexpected)
	if err := db.Transaction(func(tx *gorm.DB) error { return panel.Cleanup(tx, intent) }); err == nil {
		t.Fatal("cleanup accepted an inbound added after reservation")
	}
	if err := db.First(&target, target.Id).Error; err != nil {
		t.Fatalf("failed cleanup removed the original inbound: %v", err)
	}
}

func newLightsailScaleInPanelFixture(t *testing.T) (*gorm.DB, model.LightsailCleanupIntent, model.Inbound, model.Inbound) {
	t.Helper()
	db, err := gorm.Open(sqlite.Open(filepath.Join(t.TempDir(), "scale-in-panel.db")), &gorm.Config{
		Logger: logger.Discard, DisableForeignKeyConstraintWhenMigrating: true,
	})
	if err != nil {
		t.Fatal(err)
	}
	inner, err := db.DB()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = inner.Close() })
	if err := db.AutoMigrate(&model.Node{}, &model.Inbound{}, &model.ClientRecord{}, &model.ClientInbound{},
		&xray.ClientTraffic{}, &model.Host{}, &model.HostTombstone{}, &model.SubBalancer{}, &model.InboundFallback{},
		&model.NodeClientTraffic{}, &model.NodeClientIp{}, &model.NodePendingReset{}, &model.Setting{},
		&model.LightsailManagedNode{}, &model.LightsailInboundReplica{}); err != nil {
		t.Fatal(err)
	}
	nodes := []model.Node{{Name: "retiring", Guid: "duplicate-guid", Enable: true}, {Name: "surviving", Guid: "duplicate-guid", Enable: true}}
	scaleInPanelCreate(t, db, &nodes)
	master := model.Inbound{Tag: "master", Enable: true}
	target := model.Inbound{Tag: "retiring", NodeID: &nodes[0].Id, Enable: true}
	survivor := model.Inbound{Tag: "surviving", NodeID: &nodes[1].Id, Enable: true}
	for _, inbound := range []*model.Inbound{&master, &target, &survivor} {
		scaleInPanelCreate(t, db, inbound)
	}
	managed := model.LightsailManagedNode{
		NodeID: nodes[0].Id, AccountID: "123456789012", ProfileName: "fixture", Region: "us-east-1", InstanceName: "fixture-node", State: registry.ManagedNodeCleanup,
	}
	scaleInPanelCreate(t, db, &managed)
	scaleInPanelCreate(t, db, &model.LightsailInboundReplica{SourceInboundID: master.Id, NodeID: nodes[0].Id, ReplicaInboundID: target.Id})
	return db, model.LightsailCleanupIntent{
		ManagedNodeID: managed.Id, NodeID: managed.NodeID, AccountID: managed.AccountID,
		ProfileName: managed.ProfileName, Region: managed.Region, InstanceName: managed.InstanceName, InboundIDs: []int{target.Id},
	}, target, survivor
}

func scaleInPanelCreate(t *testing.T, db *gorm.DB, value any) {
	t.Helper()
	if err := db.Create(value).Error; err != nil {
		t.Fatal(err)
	}
}
