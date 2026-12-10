package service

import (
	"context"
	"errors"

	"github.com/mhsanaei/3x-ui/v3/internal/database"
	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/registry"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/scalein"
	"github.com/mhsanaei/3x-ui/v3/internal/web/runtime"
)

// NewLightsailScaleInCoordinator 将缩容事务接到面板数据库和已有的节点流量读取入口。
// 云操作仍由上层显式注入，构造函数不会发起网络请求。
func NewLightsailScaleInCoordinator(provider scalein.Provider) *scalein.Coordinator {
	db := database.GetDB()
	panel := NewLightsailScaleInPanel(db, func(ctx context.Context, nodeID int) (*runtime.TrafficSnapshot, error) {
		if db == nil {
			return nil, errors.New("Lightsail scale-in panel database is unavailable")
		}
		var node model.Node
		if err := db.WithContext(ctx).First(&node, nodeID).Error; err != nil {
			return nil, err
		}
		manager := runtime.GetManager()
		if manager == nil {
			return nil, errors.New("Lightsail scale-in node runtime is unavailable")
		}
		remote, err := manager.RemoteFor(&node)
		if err != nil {
			return nil, err
		}
		return remote.FetchFinalTrafficSnapshot(ctx)
	})
	return scalein.New(registry.New(db), provider, panel, nil)
}
