package database

import (
	"path/filepath"
	"testing"

	"gorm.io/driver/sqlite"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"

	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
)

func TestAllModelsIncludeLightsailOwnershipAndCleanupTables(t *testing.T) {
	want := map[string]bool{
		"lightsail_managed_nodes":    false,
		"lightsail_inbound_replicas": false,
		"lightsail_cleanup_intents":  false,
	}
	for _, mdl := range allModels() {
		switch mdl.(type) {
		case *model.LightsailManagedNode:
			want["lightsail_managed_nodes"] = true
		case *model.LightsailInboundReplica:
			want["lightsail_inbound_replicas"] = true
		case *model.LightsailCleanupIntent:
			want["lightsail_cleanup_intents"] = true
		}
	}
	for table, included := range want {
		if !included {
			t.Errorf("allModels omits Lightsail table %s", table)
		}
	}
}

func TestLightsailCreateIntentMigrationPreservesExistingData(t *testing.T) {
	gdb := openLightsailMigrationTestDB(t, "lightsail-migrate.db")
	previous := db
	db = gdb
	t.Cleanup(func() { db = previous })
	if err := gdb.AutoMigrate(&model.Setting{}, &model.LightsailCleanupIntent{}); err != nil {
		t.Fatal(err)
	}
	setting := model.Setting{Key: "existing-lightsail-setting", Value: "unchanged"}
	if err := gdb.Create(&setting).Error; err != nil {
		t.Fatal(err)
	}
	if err := initModels(); err != nil {
		t.Fatal(err)
	}
	if !gdb.Migrator().HasTable("lightsail_create_intents") || !gdb.Migrator().HasTable(&model.LightsailCleanupIntent{}) {
		t.Fatal("expected both Lightsail intent tables after migration")
	}
	var after model.Setting
	if err := gdb.First(&after, setting.Id).Error; err != nil || setting != after {
		t.Fatalf("existing setting changed during migration: %+v, %v", after, err)
	}
}

func TestCopyLightsailCreateIntentsSupportsPreviousSchema(t *testing.T) {
	source := openLightsailMigrationTestDB(t, "lightsail-source.db")
	destination := openLightsailMigrationTestDB(t, "lightsail-destination.db")
	if err := source.AutoMigrate(&model.Setting{}); err != nil {
		t.Fatal(err)
	}
	if err := destination.AutoMigrate(&model.LightsailCreateIntent{}, &model.LightsailCleanupIntent{}); err != nil {
		t.Fatal(err)
	}
	if n, err := copyTable(source, destination, &model.LightsailCreateIntent{}); err != nil || n != 0 {
		t.Fatalf("copy from previous schema = %d, %v", n, err)
	}
	if _, err := copyTable(source, destination, &model.LightsailCleanupIntent{}); err == nil {
		t.Fatal("copy unexpectedly accepted a missing required table")
	}
	if err := source.AutoMigrate(&model.LightsailCreateIntent{}); err != nil {
		t.Fatal(err)
	}
	intent := model.LightsailCreateIntent{
		PoolID: "fixture-pool", AccountID: "123456789012", ProfileName: "fixture-profile", Region: "us-east-1",
		IdempotencyKey: "fixture-create", InstanceName: "xui-fixture", AvailabilityZone: "us-east-1a",
		BundleID: "nano_3_0", BlueprintID: "debian_12", Status: "waiting", OperationID: "fixture-operation",
		OperationState: "succeeded", LeaseGeneration: 3, LeaseStartedAt: 1796868000000, LeaseUntil: 1796868060000,
	}
	if err := source.Create(&intent).Error; err != nil {
		t.Fatal(err)
	}
	if n, err := copyTable(source, destination, &model.LightsailCreateIntent{}); err != nil || n != 1 {
		t.Fatalf("copy from current schema = %d, %v", n, err)
	}
	var after model.LightsailCreateIntent
	if err := destination.First(&after, intent.ID).Error; err != nil || after != intent {
		t.Fatalf("creation intent changed during migration: %+v, %v", after, err)
	}
}

func openLightsailMigrationTestDB(t *testing.T, name string) *gorm.DB {
	t.Helper()
	gdb, err := gorm.Open(sqlite.Open(filepath.Join(t.TempDir(), name)), &gorm.Config{
		Logger:                                   logger.Discard,
		DisableForeignKeyConstraintWhenMigrating: true,
	})
	if err != nil {
		t.Fatal(err)
	}
	sqlDB, err := gdb.DB()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = sqlDB.Close() })
	return gdb
}
