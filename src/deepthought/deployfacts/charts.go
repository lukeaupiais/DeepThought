package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	helmchart "helm.sh/helm/v3/pkg/chart"
	chartloader "helm.sh/helm/v3/pkg/chart/loader"
	"helm.sh/helm/v3/pkg/cli"
	"helm.sh/helm/v3/pkg/getter"
	"helm.sh/helm/v3/pkg/registry"
	"helm.sh/helm/v3/pkg/repo"
)

// chartCache is where fetched dependency archives are kept, one file per
// repository, name and version (DEEPTHOUGHT_HELM_CACHE).
func chartCache() string {
	if dir := os.Getenv("DEEPTHOUGHT_HELM_CACHE"); dir != "" {
		return dir
	}
	return filepath.Join(os.TempDir(), "deepthought-helm-charts")
}

// lockedVersion is the version Chart.lock records for a dependency, else
// the constraint Chart.yaml gives, as `helm dependency build` resolves it.
func lockedVersion(chart *helmchart.Chart, dependency *helmchart.Dependency) string {
	if chart.Lock != nil {
		for _, locked := range chart.Lock.Dependencies {
			if locked.Name == dependency.Name && locked.Repository == dependency.Repository {
				return locked.Version
			}
		}
	}
	return dependency.Version
}

// remoteDependencies adds the dependencies a chart takes from chart
// repositories (http, https and oci) and does not already hold under
// charts/, as `helm dependency build` downloads them: the version Chart.lock
// pins (else the highest the constraint accepts), from the repository
// Chart.yaml names. Archives are cached; nothing in the repository is
// written. A dependency named twice (once under an alias) is added once:
// Helm's own alias handling makes the copies when rendering.
func remoteDependencies(chart *helmchart.Chart) error {
	held := map[string]bool{}
	for _, dependency := range chart.Dependencies() {
		held[dependency.Name()] = true
	}
	var settings *cli.EnvSettings
	var getters getter.Providers
	for _, dependency := range chart.Metadata.Dependencies {
		repository := dependency.Repository
		if held[dependency.Name] || repository == "" || strings.HasPrefix(repository, "file://") {
			continue
		}
		if !strings.HasPrefix(repository, "https://") && !strings.HasPrefix(repository, "http://") && !strings.HasPrefix(repository, "oci://") {
			// "@name" and "alias:name" refer to the user's helm repo list,
			// which is not read.
			return fmt.Errorf("dependency %s names repository %q, which is not a URL", dependency.Name, repository)
		}
		if settings == nil {
			settings = cli.New()
			cache := chartCache()
			settings.RepositoryCache = filepath.Join(cache, "repository")
			settings.RepositoryConfig = filepath.Join(cache, "repositories.yaml")
			settings.RegistryConfig = filepath.Join(cache, "registry.json")
			client, err := registry.NewClient(registry.ClientOptCredentialsFile(settings.RegistryConfig))
			if err != nil {
				return err
			}
			getters = getter.All(settings)
			for i := range getters {
				if contains(getters[i].Schemes, "oci") {
					getters[i].New = func(options ...getter.Option) (getter.Getter, error) {
						return getter.NewOCIGetter(append(options, getter.WithRegistryClient(client))...)
					}
				}
			}
		}
		version := lockedVersion(chart, dependency)
		archive, err := fetchChart(getters, repository, dependency.Name, version)
		if err != nil {
			return fmt.Errorf("dependency %s %s from %s: %w", dependency.Name, version, repository, err)
		}
		loaded, err := chartloader.LoadArchive(bytes.NewReader(archive))
		if err != nil {
			return fmt.Errorf("dependency %s: %w", dependency.Name, err)
		}
		chart.AddDependency(loaded)
		held[dependency.Name] = true
	}
	return nil
}

func contains(list []string, item string) bool {
	for _, x := range list {
		if x == item {
			return true
		}
	}
	return false
}

// fetchChart is the archive of a chart version, from the cache or the
// repository.
func fetchChart(getters getter.Providers, repository, name, version string) ([]byte, error) {
	key := sha256.Sum256([]byte(repository + "\x00" + name + "\x00" + version))
	cached := filepath.Join(chartCache(), "charts", name+"-"+hex.EncodeToString(key[:8])+".tgz")
	if data, err := os.ReadFile(cached); err == nil {
		return data, nil
	}
	var location string
	var options []getter.Option
	if strings.HasPrefix(repository, "oci://") {
		location = strings.TrimSuffix(repository, "/") + "/" + name + ":" + version
	} else {
		found, err := repo.FindChartInRepoURL(repository, name, version, "", "", "", getters)
		if err != nil {
			return nil, err
		}
		location = found
		options = append(options, getter.WithURL(repository))
	}
	scheme := strings.SplitN(location, "://", 2)[0]
	get, err := getters.ByScheme(scheme)
	if err != nil {
		return nil, err
	}
	data, err := get.Get(location, options...)
	if err != nil {
		return nil, err
	}
	if err := os.MkdirAll(filepath.Dir(cached), 0o755); err != nil {
		return nil, err
	}
	staged := fmt.Sprintf("%s.%d", cached, os.Getpid())
	if err := os.WriteFile(staged, data.Bytes(), 0o644); err != nil {
		return nil, err
	}
	return data.Bytes(), os.Rename(staged, cached)
}
