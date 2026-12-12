package model

// LightsailCreateIntent 在提交云请求前固定创建意图，并保存云操作回执和执行租约。
type LightsailCreateIntent struct {
	ID               int64  `gorm:"primaryKey;autoIncrement"`
	PoolID           string `gorm:"not null;uniqueIndex:idx_lightsail_create_scope,priority:1"`
	AccountID        string `gorm:"not null;uniqueIndex:idx_lightsail_create_scope,priority:2"`
	ProfileName      string `gorm:"not null"`
	Region           string `gorm:"not null;uniqueIndex:idx_lightsail_create_scope,priority:3"`
	IdempotencyKey   string `gorm:"not null;uniqueIndex:idx_lightsail_create_scope,priority:4"`
	InstanceName     string `gorm:"not null;uniqueIndex"`
	AvailabilityZone string `gorm:"not null"`
	BundleID         string `gorm:"not null"`
	BlueprintID      string `gorm:"not null"`
	Status           string `gorm:"not null;index"`
	OperationID      string `gorm:"not null"`
	OperationState   string `gorm:"not null"`
	FailureCode      string `gorm:"not null"`
	LeaseGeneration  int64  `gorm:"not null"`
	LeaseStartedAt   int64  `gorm:"not null"`
	LeaseUntil       int64  `gorm:"not null"`
	CreatedAt        int64  `gorm:"autoCreateTime:milli"`
	UpdatedAt        int64  `gorm:"autoUpdateTime:milli"`
}

func (LightsailCreateIntent) TableName() string { return "lightsail_create_intents" }
