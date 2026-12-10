package service

import (
	"context"
	"errors"
	"slices"

	"github.com/mhsanaei/3x-ui/v3/internal/database"
	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/registry"
	"github.com/mhsanaei/3x-ui/v3/internal/web/runtime"
	"github.com/mhsanaei/3x-ui/v3/internal/xray"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

var (
	errLightsailScaleInGraph = errors.New("Lightsail cleanup panel relationships changed")
	errLightsailScaleInDrain = errors.New("Lightsail cleanup inbounds are still published")
)

type LightsailScaleInPanel struct {
	db    *gorm.DB
	fetch func(context.Context, int) (*runtime.TrafficSnapshot, error)
}

func NewLightsailScaleInPanel(db *gorm.DB, fetch func(context.Context, int) (*runtime.TrafficSnapshot, error)) *LightsailScaleInPanel {
	return &LightsailScaleInPanel{db: db, fetch: fetch}
}

// SerializeMutation 把缩容事务与普通节点流量及面板写操作放在同一个串行写入口。
func (p *LightsailScaleInPanel) SerializeMutation(apply func() error) error {
	return submitTrafficWrite(apply)
}

// Drain 从订阅内容中移除目标入站，节点保持可用以归集最后一次流量。
func (p *LightsailScaleInPanel) Drain(tx *gorm.DB, intent model.LightsailCleanupIntent) error {
	if _, err := lightsailScaleInInbounds(tx, intent); err != nil {
		return err
	}
	return tx.Model(&model.Inbound{}).Where("node_id = ?", intent.NodeID).
		UpdateColumn("exclude_from_sub", true).Error
}

func (p *LightsailScaleInPanel) VerifyDrain(tx *gorm.DB, intent model.LightsailCleanupIntent) error {
	inbounds, err := lightsailScaleInInbounds(tx, intent)
	if err != nil {
		return err
	}
	return verifyLightsailScaleInDrain(inbounds)
}

func verifyLightsailScaleInDrain(inbounds []model.Inbound) error {
	for _, inbound := range inbounds {
		if !inbound.ExcludeFromSub {
			return errLightsailScaleInDrain
		}
	}
	return nil
}

// Cleanup 只删除已确认退役节点的入站和关联。客户端主记录与已归集流量仍由中心面板持有。
func (p *LightsailScaleInPanel) Cleanup(tx *gorm.DB, intent model.LightsailCleanupIntent) error {
	inbounds, err := lightsailScaleInInbounds(tx, intent)
	if err != nil {
		return err
	}
	if err := verifyLightsailScaleInDrain(inbounds); err != nil {
		return err
	}
	guids, err := lightsailScaleInAttributionKeys(tx, intent.NodeID)
	if err != nil {
		return err
	}
	if len(inbounds) > 0 {
		if err := deleteLightsailScaleInInbounds(tx, intent, inbounds); err != nil {
			return err
		}
	}
	if err := tx.Where("node_id = ?", intent.NodeID).Delete(&model.LightsailInboundReplica{}).Error; err != nil {
		return err
	}
	return deleteNodeRecords(tx, intent.NodeID, guids)
}

// Invalidate 在数据库事务提交后刷新订阅缓存，只清理已经退役的节点缓存。
func (p *LightsailScaleInPanel) Invalidate(nodeID int) {
	InvalidateSubData()
	var remaining int64
	if p.db != nil && p.db.Model(&model.Node{}).Where("id = ?", nodeID).Count(&remaining).Error == nil && remaining == 0 {
		invalidateDeletedNode(nodeID)
		(&InboundService{}).ClearNodeOnlineClients(nodeID)
	}
}

func lightsailScaleInInbounds(tx *gorm.DB, intent model.LightsailCleanupIntent) ([]model.Inbound, error) {
	if tx == nil || intent.ManagedNodeID <= 0 || intent.NodeID <= 0 {
		return nil, errLightsailScaleInGraph
	}
	// 与常规流量写入使用相同的归属行锁，锁内确认清理快照仍属于原节点。
	var managed model.LightsailManagedNode
	err := tx.Clauses(clause.Locking{Strength: "UPDATE"}).Select("id").Where(
		"id = ? AND node_id = ? AND state = ? AND account_id = ? AND profile_name = ? AND region = ? AND instance_name = ?",
		intent.ManagedNodeID, intent.NodeID, registry.ManagedNodeCleanup, intent.AccountID, intent.ProfileName, intent.Region, intent.InstanceName,
	).Take(&managed).Error
	if err != nil {
		return nil, errLightsailScaleInGraph
	}
	var node model.Node
	if err := tx.Select("id").Where("id = ?", intent.NodeID).Take(&node).Error; err != nil {
		return nil, errLightsailScaleInGraph
	}
	var inbounds []model.Inbound
	if err := tx.Select("id", "node_id", "tag", "enable", "exclude_from_sub", "origin_node_guid").
		Where("node_id = ?", intent.NodeID).Order("id").Find(&inbounds).Error; err != nil {
		return nil, err
	}
	if len(inbounds) != len(intent.InboundIDs) {
		return nil, errLightsailScaleInGraph
	}
	for i, inbound := range inbounds {
		if inbound.Id != intent.InboundIDs[i] {
			return nil, errLightsailScaleInGraph
		}
	}
	var replicaIDs []int
	if err := tx.Table("lightsail_inbound_replicas AS replicas").
		Joins("LEFT JOIN inbounds AS sources ON sources.id = replicas.source_inbound_id").
		Where("replicas.node_id = ?", intent.NodeID).
		Select("CASE WHEN sources.id IS NOT NULL AND sources.node_id IS NULL THEN replicas.replica_inbound_id ELSE 0 END").
		Order("replicas.replica_inbound_id").Scan(&replicaIDs).Error; err != nil {
		return nil, err
	}
	if !slices.Equal(replicaIDs, intent.InboundIDs) {
		return nil, errLightsailScaleInGraph
	}
	if len(inbounds) != 0 {
		attached := lightsailScaleInAttached(tx, intent.NodeID)
		var external int64
		if err := tx.Model(&model.LightsailInboundReplica{}).Where("source_inbound_id IN (?)", attached).Count(&external).Error; err != nil {
			return nil, err
		}
		if external != 0 {
			return nil, errLightsailScaleInGraph
		}
		if err := tx.Model(&model.InboundFallback{}).
			Where("(master_id IN (?) AND child_id > 0 AND child_id NOT IN (?)) OR (child_id IN (?) AND master_id NOT IN (?))",
				attached, attached, attached, attached).Count(&external).Error; err != nil {
			return nil, err
		}
		if external != 0 {
			return nil, errLightsailScaleInGraph
		}
	}
	return inbounds, nil
}

func lightsailScaleInAttached(tx *gorm.DB, nodeID int) *gorm.DB {
	return tx.Model(&model.Inbound{}).Select("id").Where("node_id = ?", nodeID)
}

func deleteLightsailScaleInInbounds(tx *gorm.DB, intent model.LightsailCleanupIntent, inbounds []model.Inbound) error {
	attached := lightsailScaleInAttached(tx, intent.NodeID)
	clientService := &ClientService{}
	for _, inbound := range inbounds {
		if err := clientService.DetachInbound(tx, inbound.Id); err != nil {
			return err
		}
	}
	if err := relocateLightsailScaleInTraffic(tx, attached); err != nil {
		return err
	}
	if _, err := database.DeleteHosts(tx, "inbound_id IN (?)", attached); err != nil {
		return err
	}
	if err := tx.Where("master_id IN (?) OR child_id IN (?)", attached, attached).Delete(&model.InboundFallback{}).Error; err != nil {
		return err
	}
	if err := detachLightsailScaleInBalancers(tx, intent.InboundIDs); err != nil {
		return err
	}
	return tx.Where("node_id = ?", intent.NodeID).Delete(&model.Inbound{}).Error
}

func relocateLightsailScaleInTraffic(tx *gorm.DB, attached *gorm.DB) error {
	// 客户端流量按邮箱累计；把仍有其他入站关联的行迁到一条实际存在的关联上。
	var homes []struct {
		TrafficID int
		InboundID int
	}
	if err := tx.Table("client_traffics").Select("client_traffics.id AS traffic_id, MIN(inbounds.id) AS inbound_id").
		Joins("JOIN clients ON clients.email = client_traffics.email").
		Joins("JOIN client_inbounds ON client_inbounds.client_id = clients.id").
		Joins("JOIN inbounds ON inbounds.id = client_inbounds.inbound_id").
		Where("client_traffics.inbound_id IN (?)", attached).
		Group("client_traffics.id").Scan(&homes).Error; err != nil {
		return err
	}
	for _, home := range homes {
		if err := tx.Model(&xray.ClientTraffic{}).Where("id = ?", home.TrafficID).UpdateColumn("inbound_id", home.InboundID).Error; err != nil {
			return err
		}
	}
	return nil
}

func detachLightsailScaleInBalancers(tx *gorm.DB, inboundIDs []int) error {
	var balancers []model.SubBalancer
	if err := tx.Clauses(clause.Locking{Strength: "UPDATE"}).Find(&balancers).Error; err != nil {
		return err
	}
	for _, balancer := range balancers {
		before := len(balancer.InboundIds) + len(balancer.MemberWeights)
		balancer.InboundIds = slices.DeleteFunc(balancer.InboundIds, func(id int) bool {
			_, found := slices.BinarySearch(inboundIDs, id)
			return found
		})
		for _, id := range inboundIDs {
			delete(balancer.MemberWeights, id)
		}
		if len(balancer.InboundIds)+len(balancer.MemberWeights) != before {
			if err := tx.Model(&balancer).Select("inbound_ids", "member_weights").Updates(&balancer).Error; err != nil {
				return err
			}
		}
	}
	return nil
}

func lightsailScaleInAttributionKeys(tx *gorm.DB, nodeID int) ([]string, error) {
	keys := []string{synthNodeGuid(nodeID)}
	var node model.Node
	if err := tx.Select("guid").Where("id = ?", nodeID).Take(&node).Error; err != nil {
		return nil, err
	}
	if node.Guid == "" || node.Guid == keys[0] {
		return keys, nil
	}
	var local model.Setting
	err := tx.Select("value").Where("key = ?", "panelGuid").Take(&local).Error
	if err != nil && !errors.Is(err, gorm.ErrRecordNotFound) {
		return nil, err
	}
	if node.Guid == local.Value || node.Guid == defaultValueMap["panelGuid"] {
		return keys, nil
	}
	var shared int64
	if err := tx.Model(&model.Node{}).Where("id <> ? AND guid = ?", nodeID, node.Guid).Count(&shared).Error; err != nil {
		return nil, err
	}
	if shared == 0 {
		if err := tx.Model(&model.Inbound{}).Where("origin_node_guid = ? AND (node_id IS NULL OR node_id <> ?)", node.Guid, nodeID).Count(&shared).Error; err != nil {
			return nil, err
		}
	}
	if shared == 0 {
		keys = append(keys, node.Guid)
	}
	return keys, nil
}
