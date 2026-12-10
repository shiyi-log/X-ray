package service

import (
	"context"
	"errors"
	"sort"
	"strings"

	"gorm.io/gorm"

	"github.com/mhsanaei/3x-ui/v3/internal/database"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/awsread"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/plan"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/registry"
)

type LightsailPreviewReader interface {
	Identity(context.Context) (awsread.Identity, error)
	ListInstances(context.Context, string) ([]awsread.Instance, error)
}

type LightsailPreview struct {
	AccountID   string                   `json:"accountId"`
	ProfileName string                   `json:"profileName"`
	Regions     []LightsailPreviewRegion `json:"regions"`
}

type LightsailPreviewRegion struct {
	Region           string                     `json:"region"`
	TargetCount      *int                       `json:"targetCount"`
	Total            int                        `json:"total"`
	Ready            int                        `json:"ready"`
	Pending          int                        `json:"pending"`
	Unavailable      int                        `json:"unavailable"`
	Unmanaged        int                        `json:"unmanaged"`
	Unverified       int                        `json:"unverified"`
	Missing          int                        `json:"missing"`
	CreateCount      int                        `json:"createCount"`
	DeleteCandidates []LightsailPreviewDeletion `json:"deleteCandidates"`
	BlockReasons     []string                   `json:"blockReasons"`
	Instances        []LightsailPreviewInstance `json:"instances"`
}

type LightsailPreviewInstance struct {
	Name           string `json:"name"`
	State          string `json:"state"`
	Classification string `json:"classification"`
	NodeID         int    `json:"nodeId,omitempty"`
}

type LightsailPreviewDeletion struct {
	Name            string `json:"name"`
	NodeID          int    `json:"nodeId"`
	AffectedClients int    `json:"affectedClients"`
	SharedClients   int    `json:"sharedClients"`
}

type lightsailPreviewRegistration struct {
	Region       string
	InstanceName string
	State        string
	PanelNodeID  int
	PanelEnabled bool
}

// PreviewLightsail 用已保存账号读取完整库存，不改动实例或本地登记。
func PreviewLightsail(ctx context.Context, profileName, accountID, rawTargets string, reader LightsailPreviewReader) (LightsailPreview, error) {
	profileName = strings.TrimSpace(profileName)
	accountID = strings.TrimSpace(accountID)
	if err := lightsail.ValidateProfileName(profileName); err != nil {
		return LightsailPreview{}, errors.New("A valid saved AWS named profile is required")
	}
	if !validLightsailAccountID(accountID) {
		return LightsailPreview{}, errors.New("Verify and save the AWS account before requesting a Lightsail preview")
	}
	targets, err := lightsail.ParseRegionTargets(rawTargets)
	if err != nil {
		return LightsailPreview{}, errors.New("Saved Lightsail region targets are invalid")
	}
	if reader == nil {
		return LightsailPreview{}, errors.New("AWS profile verification failed")
	}
	identity, err := reader.Identity(ctx)
	if err != nil {
		return LightsailPreview{}, errors.New("AWS profile verification failed")
	}
	if identity.AccountID != accountID {
		return LightsailPreview{}, errors.New("AWS profile account does not match the saved account")
	}

	db := database.GetDB()
	registrations, err := readLightsailPreviewRegistrations(ctx, db, accountID, profileName)
	if err != nil {
		return LightsailPreview{}, err
	}
	targetByRegion := make(map[string]lightsail.RegionTarget, len(targets))
	regionNames := make([]string, 0, len(targets)+len(registrations))
	for _, target := range targets {
		targetByRegion[target.Region] = target
		regionNames = append(regionNames, target.Region)
	}
	for region := range registrations {
		if _, configured := targetByRegion[region]; !configured {
			regionNames = append(regionNames, region)
		}
	}
	sort.Strings(regionNames)

	result := LightsailPreview{
		AccountID: accountID, ProfileName: profileName,
		Regions: make([]LightsailPreviewRegion, 0, len(regionNames)),
	}
	ownedByRegion := make(map[string][]plan.Instance, len(regionNames))
	inventoryIncomplete := false
	for _, name := range regionNames {
		row := LightsailPreviewRegion{
			Region: name, BlockReasons: []string{},
			Instances: []LightsailPreviewInstance{}, DeleteCandidates: []LightsailPreviewDeletion{},
		}
		if target, configured := targetByRegion[name]; configured {
			row.TargetCount = &target.TargetCount
		}
		inventory, err := reader.ListInstances(ctx, name)
		if ctx.Err() != nil {
			return LightsailPreview{}, ctx.Err()
		}
		if err != nil {
			row.BlockReasons = append(row.BlockReasons, "inventory_unavailable")
			inventoryIncomplete = true
		} else {
			ownedByRegion[name] = row.classifyInventory(inventory, registrations[name], accountID, profileName)
		}
		result.Regions = append(result.Regions, row)
	}

	for index := range result.Regions {
		row := &result.Regions[index]
		if row.TargetCount == nil {
			continue
		}
		if inventoryIncomplete {
			if len(row.BlockReasons) == 0 || row.BlockReasons[0] != "inventory_unavailable" {
				row.BlockReasons = append(row.BlockReasons, "incomplete_inventory")
			}
			continue
		}
		if len(row.BlockReasons) != 0 {
			continue
		}
		if err := row.previewActions(ctx, db, targetByRegion[row.Region], registrations[row.Region], ownedByRegion[row.Region], accountID, profileName); err != nil {
			return LightsailPreview{}, err
		}
	}
	return result, nil
}

func readLightsailPreviewRegistrations(ctx context.Context, db *gorm.DB, accountID, profileName string) (map[string]map[string]lightsailPreviewRegistration, error) {
	if db == nil {
		return nil, errors.New("Lightsail node registry could not be read")
	}
	var entries []lightsailPreviewRegistration
	err := db.WithContext(ctx).Table("lightsail_managed_nodes AS managed").
		Select("managed.region, managed.instance_name, managed.state, COALESCE(nodes.id, 0) AS panel_node_id, COALESCE(nodes.enable, FALSE) AS panel_enabled").
		Joins("LEFT JOIN nodes ON nodes.id = managed.node_id").
		Where("managed.account_id = ? AND managed.profile_name = ? AND managed.state <> ?", accountID, profileName, registry.ManagedNodeDeleted).
		Scan(&entries).Error
	if err != nil {
		return nil, errors.New("Lightsail node registry could not be read")
	}
	byRegion := make(map[string]map[string]lightsailPreviewRegistration)
	for _, entry := range entries {
		if lightsail.ValidateRegion(entry.Region) != nil || strings.TrimSpace(entry.Region) != entry.Region {
			return nil, errors.New("Lightsail node registry could not be read")
		}
		if byRegion[entry.Region] == nil {
			byRegion[entry.Region] = make(map[string]lightsailPreviewRegistration)
		}
		byRegion[entry.Region][entry.InstanceName] = entry
	}
	return byRegion, nil
}

func (row *LightsailPreviewRegion) classifyInventory(inventory []awsread.Instance, registrations map[string]lightsailPreviewRegistration, accountID, profileName string) []plan.Instance {
	row.Total = len(inventory)
	seen := make(map[string]bool, len(inventory))
	owned := make([]plan.Instance, 0, len(registrations))
	unknown := false
	for _, instance := range inventory {
		state := lightsailPreviewInstanceState(instance.State)
		entry := LightsailPreviewInstance{Name: instance.Name, State: state}
		mapping, registered := registrations[instance.Name]
		managedBy, hasManagedBy := instance.Tags[lightsail.ManagedByTag]
		project, hasProject := instance.Tags[lightsail.ProjectTag]
		tagAccount, hasAccount := instance.Tags[lightsail.AccountIDTag]
		tagProfile, hasProfile := instance.Tags[lightsail.ProfileNameTag]
		hasOwnershipTags := hasManagedBy || hasProject || hasAccount || hasProfile
		tagsMatch := managedBy == lightsail.ManagedByValue && project == lightsail.ProjectValue &&
			tagAccount == accountID && tagProfile == profileName
		seen[instance.Name] = true
		switch {
		case !registered && !hasOwnershipTags:
			row.Unmanaged++
			entry.Classification = "unmanaged"
		case !registered || !tagsMatch || mapping.PanelNodeID == 0:
			row.Unverified++
			entry.Classification = "unverified"
		default:
			entry.NodeID = mapping.PanelNodeID
			switch {
			case state == "unknown" || state == "terminated":
				unknown = true
				row.Unavailable++
				entry.Classification = "unavailable"
			case mapping.State == registry.ManagedNodeProvisioning || mapping.State == registry.ManagedNodeCleanup ||
				state == "pending" || state == "starting" || state == "stopping" ||
				state == "rebooting" || state == "shutting-down" || state == "deleting":
				row.Pending++
				entry.Classification = "pending"
			case state == "running" && mapping.State == registry.ManagedNodeReady && mapping.PanelEnabled:
				row.Ready++
				entry.Classification = "ready"
			default:
				row.Unavailable++
				entry.Classification = "unavailable"
			}
			owned = append(owned, plan.Instance{
				ID: instance.Name, Region: row.Region, CreatedAt: instance.CreatedAt,
				Status: state, Tags: instance.Tags,
			})
		}
		row.Instances = append(row.Instances, entry)
	}
	for name := range registrations {
		if !seen[name] {
			row.Missing++
		}
	}
	sort.Slice(row.Instances, func(i, j int) bool { return row.Instances[i].Name < row.Instances[j].Name })
	if row.Unverified > 0 {
		row.BlockReasons = append(row.BlockReasons, "unverified_ownership")
	}
	if row.Missing > 0 {
		row.BlockReasons = append(row.BlockReasons, "missing_managed_instances")
	}
	if unknown {
		row.BlockReasons = append(row.BlockReasons, "unstable_capacity")
	}
	return owned
}

func lightsailPreviewInstanceState(value string) string {
	state := strings.ToLower(strings.TrimSpace(value))
	switch state {
	case "pending", "starting", "running", "stopping", "stopped", "rebooting", "shutting-down", "deleting", "terminated":
		return state
	default:
		return "unknown"
	}
}

func (row *LightsailPreviewRegion) previewActions(ctx context.Context, db *gorm.DB, target lightsail.RegionTarget, registrations map[string]lightsailPreviewRegistration, owned []plan.Instance, accountID, profileName string) error {
	if len(owned) < target.TargetCount && target.AvailabilityZone == "" {
		row.BlockReasons = append(row.BlockReasons, "availability_zone_required")
		return nil
	}
	// 缩容时先等待在途任务或不可用节点得到核实，不挑其他节点代删。
	if len(owned) > target.TargetCount && row.Pending+row.Unavailable > 0 {
		row.BlockReasons = append(row.BlockReasons, "unstable_capacity")
		return nil
	}
	actions, err := plan.Plan(plan.Config{
		AccountID: accountID, ProfileName: profileName,
		Regions: []plan.RegionTarget{{
			Region: target.Region, AvailabilityZone: target.AvailabilityZone,
			BundleID: target.BundleID, BlueprintID: target.BlueprintID, TargetCount: target.TargetCount,
		}},
	}, owned)
	if err != nil {
		return errors.New("Saved Lightsail region targets are invalid")
	}

	nodeIDs := make([]int, 0, len(actions))
	for _, action := range actions {
		switch action.Kind {
		case plan.Create:
			row.CreateCount++
		case plan.Delete:
			nodeIDs = append(nodeIDs, registrations[action.InstanceID].PanelNodeID)
		}
	}
	if len(nodeIDs) == 0 {
		return nil
	}
	impacts, err := readLightsailPreviewDeletionImpact(ctx, db, nodeIDs)
	if err != nil {
		row.BlockReasons = append(row.BlockReasons, "cleanup_impact_unavailable")
		return nil
	}
	for _, action := range actions {
		id := registrations[action.InstanceID].PanelNodeID
		candidate := impacts[id]
		candidate.NodeID = id
		candidate.Name = action.InstanceID
		row.DeleteCandidates = append(row.DeleteCandidates, candidate)
	}
	return nil
}

func readLightsailPreviewDeletionImpact(ctx context.Context, db *gorm.DB, nodeIDs []int) (map[int]LightsailPreviewDeletion, error) {
	var impacts []LightsailPreviewDeletion
	err := db.WithContext(ctx).Table("client_inbounds AS selected").
		Select(`target.node_id AS node_id,
			COUNT(DISTINCT selected.client_id) AS affected_clients,
			COUNT(DISTINCT CASE WHEN EXISTS (
				SELECT 1 FROM client_inbounds AS other
				JOIN inbounds AS attached ON attached.id = other.inbound_id
				WHERE other.client_id = selected.client_id
					AND (attached.node_id IS NULL OR attached.node_id <> target.node_id)
			) THEN selected.client_id END) AS shared_clients`).
		Joins("JOIN inbounds AS target ON target.id = selected.inbound_id").
		Where("target.node_id IN ?", nodeIDs).
		Group("target.node_id").Scan(&impacts).Error
	if err != nil {
		return nil, err
	}
	byNode := make(map[int]LightsailPreviewDeletion, len(impacts))
	for _, impact := range impacts {
		byNode[impact.NodeID] = impact
	}
	return byNode, nil
}
