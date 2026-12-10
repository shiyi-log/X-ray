package controller

import (
	"context"
	"errors"
	"net/http"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail"
	"github.com/mhsanaei/3x-ui/v3/internal/lightsail/awsread"
	"github.com/mhsanaei/3x-ui/v3/internal/web/service"
)

type lightsailReader interface {
	service.LightsailPreviewReader
	Regions(context.Context) ([]awsread.Region, error)
	AvailabilityZones(context.Context, string) ([]string, error)
	Bundles(context.Context, string) ([]awsread.Bundle, error)
	Blueprints(context.Context, string) ([]awsread.Blueprint, error)
}

type lightsailProfileForm struct {
	ProfileName string  `json:"profileName"`
	Region      *string `json:"region"`
}

func (a *SettingController) lightsailReader(c *gin.Context, profile string) (lightsailReader, bool) {
	reader, err := a.newLightsailReader(c.Request.Context(), profile)
	if err != nil {
		pureJsonMsg(c, http.StatusOK, false, err.Error())
		return nil, false
	}
	return reader, true
}

func (a *SettingController) newLightsailReader(ctx context.Context, profile string) (lightsailReader, error) {
	profile = strings.TrimSpace(profile)
	if err := lightsail.ValidateProfileName(profile); err != nil {
		return nil, errors.New("A valid saved AWS named profile is required")
	}
	factory := a.lightsailReaderFactory
	if factory == nil {
		factory = func(ctx context.Context, profile string) (lightsailReader, error) {
			return awsread.NewFromProfile(ctx, profile)
		}
	}
	reader, err := factory(ctx, profile)
	if err != nil || reader == nil {
		return nil, errors.New("AWS named profile could not be loaded")
	}
	return reader, nil
}

func (a *SettingController) verifyLightsailProfile(c *gin.Context) {
	var form lightsailProfileForm
	if err := c.ShouldBindJSON(&form); err != nil {
		pureJsonMsg(c, http.StatusOK, false, "A valid AWS named profile is required")
		return
	}
	reader, ok := a.lightsailReader(c, form.ProfileName)
	if !ok {
		return
	}
	identity, err := reader.Identity(c.Request.Context())
	if err != nil {
		pureJsonMsg(c, http.StatusOK, false, "AWS profile verification failed")
		return
	}
	jsonObj(c, identity, nil)
}

func (a *SettingController) listLightsailRegions(c *gin.Context) {
	var form lightsailProfileForm
	if err := c.ShouldBindJSON(&form); err != nil {
		pureJsonMsg(c, http.StatusOK, false, "A valid AWS named profile is required")
		return
	}
	reader, ok := a.lightsailReader(c, form.ProfileName)
	if !ok {
		return
	}
	regions, err := reader.Regions(c.Request.Context())
	if err != nil {
		pureJsonMsg(c, http.StatusOK, false, "Lightsail regions could not be read")
		return
	}
	jsonObj(c, regions, nil)
}

func (a *SettingController) listLightsailZones(c *gin.Context) {
	var form lightsailProfileForm
	if err := c.ShouldBindJSON(&form); err != nil {
		pureJsonMsg(c, http.StatusOK, false, "A valid Lightsail region is required")
		return
	}
	region := ""
	if form.Region != nil {
		region = strings.TrimSpace(*form.Region)
	}
	if err := lightsail.ValidateRegion(region); err != nil {
		pureJsonMsg(c, http.StatusOK, false, "A valid Lightsail region is required")
		return
	}
	reader, ok := a.lightsailReader(c, form.ProfileName)
	if !ok {
		return
	}
	zones, err := reader.AvailabilityZones(c.Request.Context(), region)
	if err != nil {
		pureJsonMsg(c, http.StatusOK, false, "Lightsail availability zones could not be read")
		return
	}
	jsonObj(c, zones, nil)
}

func (a *SettingController) getLightsailCatalog(c *gin.Context) {
	var form lightsailProfileForm
	if err := c.ShouldBindJSON(&form); err != nil {
		pureJsonMsg(c, http.StatusOK, false, "A valid Lightsail region is required")
		return
	}
	region := ""
	if form.Region != nil {
		region = strings.TrimSpace(*form.Region)
	}
	if err := lightsail.ValidateRegion(region); err != nil {
		pureJsonMsg(c, http.StatusOK, false, "A valid Lightsail region is required")
		return
	}
	reader, ok := a.lightsailReader(c, form.ProfileName)
	if !ok {
		return
	}
	bundles, err := reader.Bundles(c.Request.Context(), region)
	if err != nil {
		pureJsonMsg(c, http.StatusOK, false, "Lightsail bundles could not be read")
		return
	}
	blueprints, err := reader.Blueprints(c.Request.Context(), region)
	if err != nil {
		pureJsonMsg(c, http.StatusOK, false, "Lightsail blueprints could not be read")
		return
	}
	jsonObj(c, gin.H{"bundles": bundles, "blueprints": blueprints}, nil)
}

func (a *SettingController) previewLightsail(c *gin.Context) {
	c.Header("Cache-Control", "no-store")
	ctx, cancel := context.WithTimeout(c.Request.Context(), 30*time.Second)
	defer cancel()

	settings, err := a.settingService.GetLightsailPreviewSettings(ctx)
	if err != nil {
		pureJsonMsg(c, http.StatusOK, false, "Saved Lightsail settings could not be read")
		return
	}
	if settings.AccountID == "" {
		pureJsonMsg(c, http.StatusOK, false, "Verify and save the AWS account before requesting a Lightsail preview")
		return
	}
	reader, err := a.newLightsailReader(ctx, settings.ProfileName)
	if err != nil {
		pureJsonMsg(c, http.StatusOK, false, err.Error())
		return
	}
	preview, err := service.PreviewLightsail(ctx, settings.ProfileName, settings.AccountID, settings.RegionTargets, reader)
	if err != nil {
		pureJsonMsg(c, http.StatusOK, false, err.Error())
		return
	}
	jsonObj(c, preview, nil)
}
