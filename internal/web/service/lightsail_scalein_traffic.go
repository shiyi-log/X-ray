package service

import (
	"context"
	"errors"
	"maps"
	"slices"
	"strings"

	"gorm.io/gorm"
	"gorm.io/gorm/clause"

	"github.com/mhsanaei/3x-ui/v3/internal/database"
	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/scalein"
	"github.com/mhsanaei/3x-ui/v3/internal/web/runtime"
	"github.com/mhsanaei/3x-ui/v3/internal/xray"
)

var errLightsailTailSnapshot = errors.New("Lightsail final traffic snapshot is incomplete")
var errLightsailTailBaseline = errors.New("Lightsail final traffic baseline is uncertain")

// PrepareFinalTraffic 获取已摘流节点的尾流量快照，并返回可与意图阶段一并提交的数据库写入。
func (p *LightsailScaleInPanel) PrepareFinalTraffic(ctx context.Context, intent model.LightsailCleanupIntent) (func(*gorm.DB) error, error) {
	if p == nil || p.fetch == nil {
		return nil, errLightsailTailSnapshot
	}
	snap, err := p.fetch(ctx, intent.NodeID)
	if err != nil {
		return nil, errLightsailTailSnapshot
	}
	if err := verifyLightsailQuietSnapshot(snap); err != nil {
		return nil, err
	}
	return func(tx *gorm.DB) error {
		inbounds, err := lightsailScaleInInbounds(tx, intent)
		if err != nil {
			return err
		}
		if err := verifyLightsailScaleInDrain(inbounds); err != nil {
			return err
		}
		var node model.Node
		if err := tx.Select("guid").First(&node, intent.NodeID).Error; err != nil {
			return err
		}
		emails, err := lightsailTailClientEmails(tx, intent)
		if err != nil {
			return err
		}
		counters, err := lightsailTailCounters(intent.NodeID, node.Guid, inbounds, snap.Inbounds, emails)
		if err != nil {
			return err
		}
		return applyLightsailTailCounters(tx, intent.NodeID, counters)
	}, nil
}

func verifyLightsailQuietSnapshot(snap *runtime.TrafficSnapshot) error {
	if snap == nil || snap.OnlineEmails == nil && snap.OnlineTree == nil {
		return errLightsailTailSnapshot
	}
	if len(snap.OnlineEmails) != 0 {
		return scalein.ErrTrafficActive
	}
	for _, values := range snap.OnlineTree {
		if len(values) != 0 {
			return scalein.ErrTrafficActive
		}
	}
	for _, values := range snap.ActiveInboundTree {
		if len(values) != 0 {
			return scalein.ErrTrafficActive
		}
	}
	return nil
}

func lightsailTailClientEmails(tx *gorm.DB, intent model.LightsailCleanupIntent) (map[string]struct{}, error) {
	var clients []model.ClientRecord
	err := tx.Table("clients").Distinct("clients.id", "clients.email").
		Joins("JOIN client_inbounds ON client_inbounds.client_id = clients.id").
		Joins("JOIN inbounds ON inbounds.id = client_inbounds.inbound_id").
		Where("inbounds.node_id = ?", intent.NodeID).
		Order("clients.id").Find(&clients).Error
	if err != nil {
		return nil, err
	}
	if len(clients) != len(intent.ClientIDs) {
		return nil, errLightsailTailSnapshot
	}
	emails := make(map[string]struct{}, len(clients))
	for i, client := range clients {
		if intent.ClientIDs[i] != client.Id || client.Email == "" {
			return nil, errLightsailTailSnapshot
		}
		emails[client.Email] = struct{}{}
	}
	return emails, nil
}

func lightsailTailCounters(nodeID int, nodeGUID string, inbounds []model.Inbound, reported []*model.Inbound, emails map[string]struct{}) (map[string]xray.ClientTraffic, error) {
	if len(inbounds) != len(reported) {
		return nil, errLightsailTailSnapshot
	}
	prefix := nodeTagPrefix(&nodeID)
	tags := make(map[string]struct{}, len(inbounds))
	for _, inbound := range inbounds {
		tags[strings.TrimPrefix(inbound.Tag, prefix)] = struct{}{}
	}
	counters := make(map[string]xray.ClientTraffic, len(emails))
	for _, inbound := range reported {
		if inbound == nil || inbound.Tag == "" || (inbound.NodeID != nil && *inbound.NodeID != 0) ||
			(inbound.OriginNodeGuid != "" && inbound.OriginNodeGuid != nodeGUID) {
			return nil, errLightsailTailSnapshot
		}
		tag := strings.TrimPrefix(inbound.Tag, prefix)
		if _, known := tags[tag]; !known {
			return nil, errLightsailTailSnapshot
		}
		delete(tags, tag)
		attached, membershipKnown := snapshotAttachedEmails(inbound.Settings)
		for _, reported := range inbound.ClientStats {
			if _, known := emails[reported.Email]; !known {
				// 节点可能保留已解除关联的旧计数；只有节点配置也确认该客户端已解绑时才忽略。
				if _, stillAttached := attached[strings.ToLower(reported.Email)]; membershipKnown && !stillAttached {
					continue
				}
				return nil, errLightsailTailSnapshot
			}
			if reported.Up < 0 || reported.Down < 0 || reported.Up > database.TrafficMax || reported.Down > database.TrafficMax {
				return nil, errLightsailTailSnapshot
			}
			// 同一邮箱的节点累计值可能出现在多个副本中，按方向取最大值。
			counter := counters[reported.Email]
			counter.Up = max(counter.Up, reported.Up)
			counter.Down = max(counter.Down, reported.Down)
			counter.LastOnline = max(counter.LastOnline, reported.LastOnline)
			counters[reported.Email] = counter
		}
	}
	if len(tags) != 0 || len(counters) != len(emails) {
		return nil, errLightsailTailSnapshot
	}
	return counters, nil
}

func applyLightsailTailCounters(tx *gorm.DB, nodeID int, counters map[string]xray.ClientTraffic) error {
	if len(counters) == 0 {
		return nil
	}
	resets, err := pendingNodeResetEmails(tx, nodeID)
	if err != nil {
		return err
	}
	var rows []model.NodeClientTraffic
	if err := tx.Where("node_id = ?", nodeID).Find(&rows).Error; err != nil {
		return err
	}
	baselines := make(map[string]nodeTrafficCounter, len(rows))
	for _, row := range rows {
		baselines[row.Email] = nodeTrafficCounter{Up: row.Up, Down: row.Down}
	}
	svc := &InboundService{}
	for _, email := range slices.Sorted(maps.Keys(counters)) {
		counter := counters[email]
		base, seen := baselines[email]
		if _, resetting := resets[email]; resetting || base.Up < 0 || base.Down < 0 || counter.Up < base.Up || counter.Down < base.Down ||
			(!seen && (counter.Up != 0 || counter.Down != 0)) {
			return errLightsailTailBaseline
		}
		var central xray.ClientTraffic
		if err := tx.Clauses(clause.Locking{Strength: "UPDATE"}).Select("id", "up", "down", "last_online").Where("email = ?", email).Take(&central).Error; err != nil {
			return err
		}
		up := addLightsailTailCounter(central.Up, counter.Up-base.Up)
		down := addLightsailTailCounter(central.Down, counter.Down-base.Down)
		lastOnline := max(central.LastOnline, counter.LastOnline)
		if up != central.Up || down != central.Down || lastOnline != central.LastOnline {
			if err := tx.Model(&central).UpdateColumns(map[string]any{"up": up, "down": down, "last_online": lastOnline}).Error; err != nil {
				return err
			}
		}
		if !seen || base.Up != counter.Up || base.Down != counter.Down {
			if err := svc.upsertNodeBaseline(tx, nodeID, email, counter.Up, counter.Down); err != nil {
				return err
			}
		}
	}
	return nil
}

func addLightsailTailCounter(current, delta int64) int64 {
	current = clampTrafficCounter(current)
	return current + min(delta, database.TrafficMax-current)
}
