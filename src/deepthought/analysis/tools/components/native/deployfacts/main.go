// Command deployfacts renders the deployment descriptions of a repository
// with the tools that define them and prints, as JSON lines, what they
// declare:
//
//   - "compose": a Compose project as docker compose loads it
//     (compose-go): the files combined in order (a file and its override),
//     extends, include and ${VARIABLE} interpolation from the project's .env
//     file. The process environment is never read: a variable that neither
//     .env nor a default sets is written as Placeholder and listed under
//     "missing".
//   - "manifests": the YAML documents `helm template` renders for a chart
//     (after `helm dependency build`, for file:// dependencies and those of
//     chart repositories, charts.go) with its own default values (no
//     cluster, release name "release-name"), each with the template it came
//     from and the values.yaml defaults its fields hold (provenance.go),
//     or that `kustomize build` renders for a kustomization directory (no
//     plugins, no Helm inflation, loading restricted to the directory's
//     tree).
//   - "error": a description the tool could not render, with its message.
//
// Requests are read from stdin, one JSON object a line:
// {"kind": "compose", "directory": ..., "files": [every Compose file there]},
// {"kind": "helm", "directory": ...} or {"kind": "kustomize", "directory": ...},
// paths relative to ROOT. Nothing is built, pulled or run.
//
// Usage: deployfacts ROOT < requests
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"

	"github.com/Masterminds/semver/v3"
	composecli "github.com/compose-spec/compose-go/v2/cli"
	"github.com/compose-spec/compose-go/v2/dotenv"
	composeloader "github.com/compose-spec/compose-go/v2/loader"
	"github.com/compose-spec/compose-go/v2/template"
	composetypes "github.com/compose-spec/compose-go/v2/types"
	"github.com/sirupsen/logrus"
	"helm.sh/helm/v3/pkg/action"
	helmchart "helm.sh/helm/v3/pkg/chart"
	chartloader "helm.sh/helm/v3/pkg/chart/loader"
	"helm.sh/helm/v3/pkg/chartutil"
	"helm.sh/helm/v3/pkg/engine"
	"helm.sh/helm/v3/pkg/releaseutil"
	"sigs.k8s.io/kustomize/api/konfig"
	"sigs.k8s.io/kustomize/api/krusty"
	kusttypes "sigs.k8s.io/kustomize/api/types"
	"sigs.k8s.io/kustomize/kyaml/filesys"
	kyaml "sigs.k8s.io/kustomize/kyaml/yaml"
)

// Placeholder stands for text the description does not fix. It is a
// private-use character, not NUL: compose-go's volume parser reads NUL as
// the end of a spec.
const Placeholder = "\uE000"

var variable = regexp.MustCompile(`^\$\{?([A-Za-z_][A-Za-z0-9_]*)`)

// A port mapping: [host-ip:]host-port:container-port[/protocol], ports
// possibly ranges, with Placeholder where a variable was.
var portMapping = regexp.MustCompile(`^(\[?[0-9A-Fa-f.:]*\]?:)?[0-9\x{E000}-]*:[0-9\x{E000}-]+(/[a-z]+)?$`)

type request struct {
	Kind      string   `json:"kind"`
	Directory string   `json:"directory"`
	Files     []string `json:"files,omitempty"`
}

type volume struct {
	Type   string `json:"type"`             // bind, volume, tmpfs, ...
	Source string `json:"source,omitempty"` // a bind's: relative to ROOT when inside it
	Target string `json:"target"`
}

type service struct {
	Name       string   `json:"name"`
	Image      string   `json:"image,omitempty"`
	Context    *string  `json:"context,omitempty"` // relative to ROOT; "" is ROOT
	Dockerfile *string  `json:"dockerfile,omitempty"`
	DependsOn  []string `json:"depends_on,omitempty"`
	// Environment as interpolated; null for a name without a value.
	Environment map[string]*string `json:"environment,omitempty"`
	Volumes     []volume           `json:"volumes,omitempty"`
	Profiles    []string           `json:"profiles,omitempty"`
	// What the container runs, as Compose gives it (after interpolation).
	Entrypoint []string `json:"entrypoint,omitempty"`
	Command    []string `json:"command,omitempty"`
	WorkingDir string   `json:"working_dir,omitempty"`
}

type fact struct {
	Kind     string    `json:"kind"`
	Request  request   `json:"request"`
	Files    []string  `json:"files,omitempty"` // files the project read
	Services []service `json:"services,omitempty"`
	Missing  []string  `json:"missing,omitempty"`
	// An env_file was missing, so env_file entries were not applied.
	UnreadEnvFiles bool   `json:"unread_env_files,omitempty"`
	Manifests      string `json:"manifests,omitempty"`
	// Files kustomize read to render the kustomization, relative to ROOT.
	Inputs  []string `json:"inputs,omitempty"`
	Message string   `json:"message,omitempty"`
	// A chart's rendered documents in order, the values each field holds
	// (provenance.go) and the documents whose provenance is not settled.
	Documents  []renderedDocument `json:"documents,omitempty"`
	Provenance []fieldOrigin      `json:"provenance,omitempty"`
	Unsettled  []int              `json:"unsettled,omitempty"`
	// A chart that does not render with its own values renders with the
	// first of its chart-testing values files (ci/*-values.yaml) that
	// does; this is that file, relative to ROOT.
	ValuesFile string `json:"values_file,omitempty"`
	// A chart that renders with neither fails a required value ('required',
	// 'fail') without the user's values: it is rendered as `helm lint`
	// renders it, those values left empty.
	LintMode bool `json:"lint_mode,omitempty"`
	// A kustomization rendered with the files in Missing (its user
	// creates them) read as empty; with DroppedReplacements, also without
	// its replacements.
	DroppedReplacements bool `json:"dropped_replacements,omitempty"`
}

var root string

func emit(f fact) {
	out, _ := json.Marshal(f)
	fmt.Println(string(out))
}

// inside is a path relative to ROOT, or false for one outside it.
func inside(path string) (string, bool) {
	rel, err := filepath.Rel(root, path)
	if err != nil || rel == ".." || strings.HasPrefix(rel, "../") {
		return "", false
	}
	if rel == "." {
		return "", true
	}
	return filepath.ToSlash(rel), true
}

func relative(path string) string {
	if rel, ok := inside(path); ok {
		return rel
	}
	return path
}

// closingBrace is the index of the brace closing the "${" that “text“
// starts with, or -1.
func closingBrace(text string) int {
	depth := 0
	for i, c := range text {
		switch c {
		case '{':
			depth++
		case '}':
			depth--
			if depth == 0 {
				return i
			}
		}
	}
	return -1
}

func compose(r request) fact {
	directory := filepath.Join(root, r.Directory)
	environment := map[string]string{}
	if env := filepath.Join(directory, ".env"); fileExists(env) {
		values, err := dotenv.GetEnvFromFile(map[string]string{}, []string{env})
		if err != nil {
			return fact{Kind: "error", Request: r, Message: err.Error()}
		}
		environment = values
	}
	if _, ok := environment["PWD"]; !ok {
		// docker compose is run from the project directory.
		environment["PWD"] = directory
	}
	missing := map[string]bool{}
	files := []composetypes.ConfigFile{}
	for _, f := range r.Files {
		files = append(files, composetypes.ConfigFile{Filename: filepath.Join(root, f)})
	}
	details := composetypes.ConfigDetails{WorkingDir: directory, ConfigFiles: files, Environment: environment}
	// portShaped: on a second load, a scalar shaped as a port mapping
	// ("${HOST_PORT}:5432") whose variables nothing sets is written with
	// port 1 there, so that the mapping parses; nothing read from the
	// project is a port.
	portShaped := false
	// The port-shaped texts written with port 1, back to the Placeholder
	// form: an environment value shaped the same keeps it.
	ported := map[string]string{}
	// unsetValues: on a further load, the schema's checks of values are
	// skipped when a value it rejects is text a variable nothing sets
	// would have held (container_name: ${CONTAINER_NAME} in a template
	// the deploy fills): the check says nothing about the file then.
	unsetValues := false
	load := func(envFiles bool) (*composetypes.Project, error) {
		return composeloader.LoadWithContext(context.Background(), details, func(o *composeloader.Options) {
			o.SetProjectName("project", true)
			o.SkipConsistencyCheck = true
			o.SkipValidation = unsetValues
			o.SkipResolveEnvironment = !envFiles
			o.Profiles = []string{"*"}
			o.Interpolate.LookupValue = func(key string) (string, bool) {
				value, ok := environment[key]
				return value, ok
			}
			// The loader's own substitution (defaults, :?, nesting), with a
			// variable nothing sets written as Placeholder, not "".
			var replace func(text string, mapping template.Mapping, cfg *template.Config) (string, error)
			replace = func(text string, mapping template.Mapping, cfg *template.Config) (string, error) {
				value, ok, err := template.DefaultReplacementAppliedFunc(text, mapping, cfg)
				var required *template.MissingRequiredError
				if errors.As(err, &required) {
					// ${NAME?message} or ${NAME:?message}: the run that
					// deploys it must set NAME; the checkout does not.
					missing[required.Variable] = true
					// The match runs on past the variable's closing brace
					// (the loader substitutes that rest itself once the
					// variable is set), so substitute it here.
					rest := ""
					if end := closingBrace(text); end >= 0 {
						rest = text[end+1:]
					}
					tail, err := template.SubstituteWithOptions(rest, mapping, template.WithReplacementFunction(replace), template.WithoutLogging)
					return Placeholder + tail, err
				}
				if err != nil || ok {
					return value, err
				}
				if name := variable.FindStringSubmatch(text); name != nil {
					missing[name[1]] = true
				}
				return Placeholder, nil
			}
			o.Interpolate.Substitute = func(text string, mapping template.Mapping) (string, error) {
				out, err := template.SubstituteWithOptions(text, mapping, template.WithReplacementFunction(replace), template.WithoutLogging)
				if err == nil && portShaped && strings.Contains(out, Placeholder) && strings.Contains(out, ":") && portMapping.MatchString(out) {
					ported[strings.ReplaceAll(out, Placeholder, "1")] = out
					out = strings.ReplaceAll(out, Placeholder, "1")
				}
				return out, err
			}
		})
	}
	// The schema's message quotes the rejected value, escaped.
	escaped := strings.Trim(strconv.QuoteToASCII(Placeholder), `"`)
	unreadEnvFiles := false
	project, err := load(true)
	// Each fallback below is taken at most once, in whatever order the
	// loader's errors ask for them: one can uncover the next.
retry:
	for err != nil {
		message := err.Error()
		unset := strings.Contains(message, Placeholder) || strings.Contains(message, escaped)
		switch {
		case !unreadEnvFiles && strings.Contains(message, "env file"):
			// An env_file the checkout lacks (often git-ignored): the
			// services' own environment is still the project's.
			unreadEnvFiles = true
		case !portShaped && strings.Contains(message, "Port") && unset:
			// A port mapping built from variables only the deploy sets
			// (often a git-ignored .env copied from an example).
			portShaped = true
		case !unsetValues && strings.HasPrefix(message, "validating ") && unset:
			unsetValues = true
		default:
			break retry
		}
		project, err = load(!unreadEnvFiles)
	}
	if err != nil {
		return fact{Kind: "error", Request: r, Message: err.Error()}
	}
	out := fact{Kind: "compose", Request: r, UnreadEnvFiles: unreadEnvFiles}
	for _, f := range project.ComposeFiles {
		out.Files = append(out.Files, relative(f))
	}
	names := []string{}
	for name := range project.Services {
		names = append(names, name)
	}
	for name := range project.DisabledServices {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		s, ok := project.Services[name]
		if !ok {
			s = project.DisabledServices[name]
		}
		item := service{
			Name:       name,
			Image:      s.Image,
			Profiles:   s.Profiles,
			Entrypoint: s.Entrypoint,
			Command:    s.Command,
			WorkingDir: s.WorkingDir,
		}
		// A context holding text no variable sets builds no known directory.
		if s.Build != nil && s.Build.Context != "" && filepath.IsAbs(s.Build.Context) && !strings.Contains(s.Build.Context, Placeholder) {
			if context, ok := inside(s.Build.Context); ok {
				item.Context = &context
				if s.Build.Dockerfile != "" && !strings.Contains(s.Build.Dockerfile, Placeholder) {
					dockerfile := s.Build.Dockerfile
					if !filepath.IsAbs(dockerfile) {
						dockerfile = filepath.Join(s.Build.Context, dockerfile)
					}
					if rel, ok := inside(dockerfile); ok {
						item.Dockerfile = &rel
					}
				}
			}
		}
		for _, v := range s.Volumes {
			mount := volume{Type: v.Type, Target: v.Target}
			if v.Type == composetypes.VolumeTypeBind {
				mount.Source = relative(v.Source)
			}
			item.Volumes = append(item.Volumes, mount)
		}
		for dependency := range s.DependsOn {
			item.DependsOn = append(item.DependsOn, dependency)
		}
		sort.Strings(item.DependsOn)
		if len(s.Environment) > 0 {
			item.Environment = map[string]*string{}
			for k, v := range s.Environment {
				if v != nil {
					if original, ok := ported[*v]; ok {
						v = &original
					}
				}
				item.Environment[k] = v
			}
		}
		out.Services = append(out.Services, item)
	}
	for key := range missing {
		out.Missing = append(out.Missing, key)
	}
	sort.Strings(out.Missing)
	return out
}

// composeDirectory loads the Compose files of one directory as docker
// compose does: the default file it discovers there, with its override file,
// is one project (compose-go's WithDefaultConfigPath, which `docker compose`
// runs without -f), and every other file is a project of its own, as
// `docker compose -f FILE` reads it.
func composeDirectory(r request) []fact {
	directory := filepath.Join(root, r.Directory)
	used := map[string]bool{}
	out := []fact{}
	options, err := composecli.NewProjectOptions(nil, composecli.WithWorkingDirectory(directory), composecli.WithDefaultConfigPath)
	// Discovery walks up to parent directories when this one has no default
	// file; those projects are their own directory's.
	if err == nil && len(options.ConfigPaths) > 0 && filepath.Dir(options.ConfigPaths[0]) == directory {
		files := []string{}
		for _, path := range options.ConfigPaths {
			rel := relative(path)
			files = append(files, rel)
			used[rel] = true
		}
		out = append(out, compose(request{Kind: "compose", Directory: r.Directory, Files: files}))
	}
	for _, file := range r.Files {
		if !used[file] {
			out = append(out, compose(request{Kind: "compose", Directory: r.Directory, Files: []string{file}}))
		}
	}
	return out
}

// localDependencies adds the dependencies a chart takes from file://
// directories and does not already hold under charts/, as `helm dependency
// build` archives them: the directory relative to the chart (or absolute),
// loaded as it is, at a version the constraint accepts. Only directories
// inside ROOT are read.
func localDependencies(chart *helmchart.Chart, directory string) error {
	held := map[string]bool{}
	for _, dependency := range chart.Dependencies() {
		held[dependency.Name()] = true
	}
	for _, dependency := range chart.Metadata.Dependencies {
		if held[dependency.Name] || !strings.HasPrefix(dependency.Repository, "file://") {
			continue
		}
		path := strings.TrimPrefix(dependency.Repository, "file://")
		if !filepath.IsAbs(path) {
			path = filepath.Join(directory, path)
		}
		if _, ok := inside(path); !ok {
			return fmt.Errorf("dependency %s is outside the repository: %s", dependency.Name, dependency.Repository)
		}
		local, err := chartloader.LoadDir(path)
		if err != nil {
			return fmt.Errorf("dependency %s: %w", dependency.Name, err)
		}
		if dependency.Version != "" {
			constraint, err := semver.NewConstraint(dependency.Version)
			if err != nil {
				return fmt.Errorf("dependency %s has an invalid version/constraint format: %w", dependency.Name, err)
			}
			version, err := semver.NewVersion(local.Metadata.Version)
			if err != nil {
				return err
			}
			if !constraint.Check(version) {
				return fmt.Errorf("can't get a valid version for dependency %s", dependency.Name)
			}
		}
		chart.AddDependency(local)
		held[dependency.Name] = true
	}
	return nil
}

// loadChart loads a chart with its dependencies, as `helm dependency build`
// would leave it, and the directories (under ROOT or not) of the charts in
// it that were loaded from a directory, by ChartFullPath.
func loadChart(directory string) (*helmchart.Chart, map[string]string, error) {
	chart, err := chartloader.Load(directory)
	if err != nil {
		return nil, nil, err
	}
	directories := map[string]string{chart.ChartFullPath(): directory}
	// Subcharts kept as directories under charts/.
	if entries, err := os.ReadDir(filepath.Join(directory, "charts")); err == nil {
		for _, entry := range entries {
			sub := filepath.Join(directory, "charts", entry.Name())
			if !entry.IsDir() || !fileExists(filepath.Join(sub, "Chart.yaml")) {
				continue
			}
			for _, d := range chart.Dependencies() {
				if loaded, err := chartloader.LoadDir(sub); err == nil && loaded.Name() == d.Name() {
					directories[d.ChartFullPath()] = sub
				}
			}
		}
	}
	before := map[string]bool{}
	for _, d := range chart.Dependencies() {
		before[d.Name()] = true
	}
	if err := localDependencies(chart, directory); err != nil {
		return nil, nil, err
	}
	for _, dependency := range chart.Metadata.Dependencies {
		if before[dependency.Name] || !strings.HasPrefix(dependency.Repository, "file://") {
			continue
		}
		path := strings.TrimPrefix(dependency.Repository, "file://")
		if !filepath.IsAbs(path) {
			path = filepath.Join(directory, path)
		}
		for _, d := range chart.Dependencies() {
			if d.Name() == dependency.Name {
				directories[d.ChartFullPath()] = filepath.Clean(path)
			}
		}
	}
	if err := remoteDependencies(chart); err != nil {
		return nil, nil, err
	}
	if err := action.CheckDependencies(chart, chart.Metadata.Dependencies); err != nil {
		return nil, nil, err
	}
	return chart, directories, nil
}

// renderChart is what `helm template` prints for the chart (hooks aside).
func renderChart(chart *helmchart.Chart) (string, error) {
	install := action.NewInstall(&action.Configuration{})
	install.DryRun = true
	install.ClientOnly = true
	install.Replace = true
	install.IncludeCRDs = true
	install.ReleaseName = "release-name"
	install.Namespace = "default"
	install.KubeVersion = kubeVersion(chart)
	release, err := install.Run(chart, map[string]interface{}{})
	if err != nil {
		return "", err
	}
	return release.Manifest, nil
}

// kubeVersion is the Kubernetes release a chart is rendered for: Helm's
// default (v1.20.0 for a library build), or, when the chart's kubeVersion
// excludes it, the first minor release after it the chart accepts, as
// `helm template --kube-version` would be given.
func kubeVersion(chart *helmchart.Chart) *chartutil.KubeVersion {
	version := chartutil.DefaultCapabilities.KubeVersion
	constraint := chart.Metadata.KubeVersion
	if constraint == "" || chartutil.IsCompatibleRange(constraint, version.String()) {
		return &version
	}
	current, err := semver.NewVersion(version.Version)
	if err != nil {
		return &version
	}
	for minor := current.Minor() + 1; minor < current.Minor()+100; minor++ {
		candidate := fmt.Sprintf("v%d.%d.0", current.Major(), minor)
		if chartutil.IsCompatibleRange(constraint, candidate) {
			if parsed, err := chartutil.ParseKubeVersion(candidate); err == nil {
				return parsed
			}
		}
	}
	return &version
}

// renderLint is what `helm template` prints for the chart, rendered as
// `helm lint` renders it: a missing 'required' value is empty and 'fail'
// does not stop the render, and the values schema is not checked. For a
// chart that will not render without its user's values (an image tag).
func renderLint(chart *helmchart.Chart) (string, error) {
	values := map[string]interface{}{}
	if err := chartutil.ProcessDependenciesWithMerge(chart, values); err != nil {
		return "", err
	}
	capabilities := chartutil.DefaultCapabilities.Copy()
	capabilities.KubeVersion = *kubeVersion(chart)
	options := chartutil.ReleaseOptions{
		Name: "release-name", Namespace: "default", Revision: 1, IsInstall: true,
	}
	top, err := chartutil.ToRenderValuesWithSchemaValidation(chart, values, options, capabilities, true)
	if err != nil {
		return "", err
	}
	files, err := engine.Engine{LintMode: true}.Render(chart, top)
	if err != nil {
		return "", err
	}
	for name := range files {
		if strings.HasSuffix(name, "NOTES.txt") {
			delete(files, name)
		}
	}
	_, manifests, err := releaseutil.SortManifests(files, nil, releaseutil.InstallOrder)
	if err != nil {
		return "", err
	}
	var out strings.Builder
	for _, crd := range chart.CRDObjects() {
		fmt.Fprintf(&out, "---\n# Source: %s\n%s\n", crd.Filename, string(crd.File.Data))
	}
	for _, m := range manifests {
		fmt.Fprintf(&out, "---\n# Source: %s\n%s\n", m.Name, m.Content)
	}
	return out.String(), nil
}

// ciValuesFiles are a chart's chart-testing values files
// (ci/*-values.yaml), which `ct install` renders the chart with, by name.
func ciValuesFiles(directory string) []string {
	files, _ := filepath.Glob(filepath.Join(directory, "ci", "*-values.yaml"))
	sort.Strings(files)
	return files
}

// loadWith loads the chart in directory with the values of overlay (a
// values file; "" for none) over its own.
func loadWith(directory, overlay string) (*helmchart.Chart, map[string]string, error) {
	chart, directories, err := loadChart(directory)
	if err != nil || overlay == "" {
		return chart, directories, err
	}
	values, err := chartutil.ReadValuesFile(overlay)
	if err != nil {
		return nil, nil, err
	}
	chart.Values = chartutil.CoalesceTables(values.AsMap(), chart.Values)
	return chart, directories, nil
}

func helm(r request) fact {
	directory := filepath.Join(root, r.Directory)
	overlay := ""
	load := func() (*helmchart.Chart, map[string]string, error) { return loadWith(directory, overlay) }
	chart, directories, err := load()
	if err != nil {
		return fact{Kind: "error", Request: r, Message: err.Error()}
	}
	var render func(*helmchart.Chart) (string, error)
	manifest, err := renderChart(chart)
	if err != nil {
		// A chart that requires values of its user (fail "'mode' must be
		// set") renders as its own chart tests install it.
		for _, file := range ciValuesFiles(directory) {
			c, d, e := loadWith(directory, file)
			if e != nil {
				continue
			}
			if m, e := renderChart(c); e == nil {
				chart, directories, manifest, overlay, err = c, d, m, file, nil
				break
			}
		}
		if err != nil {
			if c, d, e := load(); e == nil {
				if m, e := renderLint(c); e == nil {
					chart, directories, manifest, render, err = c, d, m, renderLint, nil
				}
			}
		}
		if err != nil {
			return fact{Kind: "error", Request: r, Message: err.Error()}
		}
	}
	// The documents, not the manifest text, for a chart.
	out := fact{Kind: "manifests", Request: r}
	if overlay != "" {
		out.ValuesFile, _ = inside(overlay)
	}
	documents := splitDocuments(manifest)
	for _, d := range documents {
		out.Documents = append(out.Documents, renderedDocument{documentSource(d, chart, directories), d})
	}
	out.LintMode = render != nil
	if render == nil {
		render = renderChart
	}
	out.Provenance, out.Unsettled = provenance(load, render, documents, overlay)
	return out
}

// recording is the disk, noting every file read through it.
type recording struct {
	filesys.FileSystem
	read map[string]bool
}

func (fs recording) ReadFile(path string) ([]byte, error) {
	data, err := fs.FileSystem.ReadFile(path)
	if err == nil {
		fs.read[path] = true
	}
	return data, err
}

func (fs recording) Open(path string) (filesys.File, error) {
	file, err := fs.FileSystem.Open(path)
	if err == nil {
		fs.read[path] = true
	}
	return file, err
}

// standIns is the disk with a file missing from the checkout under ROOT
// read as an empty file: a kustomization whose generators read files its
// user creates (environment files, secrets kept out of the repository)
// renders its objects, those generated values left empty. With
// dropReplacements it also reads kustomization files without their
// replacements, which fail when a value they copy was in such a file.
type standIns struct {
	filesys.FileSystem
	missing          map[string]bool
	dropReplacements bool
}

func (fs standIns) standIn(path string) bool {
	if isKustomizationFile(path) {
		return false // kustomize looks for each name it accepts
	}
	abs, err := filepath.Abs(path)
	if err != nil {
		return false
	}
	if _, ok := inside(abs); !ok {
		return false
	}
	if _, err := os.Lstat(abs); !errors.Is(err, os.ErrNotExist) {
		return false
	}
	info, err := os.Stat(filepath.Dir(abs))
	return err == nil && info.IsDir()
}

func (fs standIns) CleanedAbs(path string) (filesys.ConfirmedDir, string, error) {
	if fs.standIn(path) {
		abs, _ := filepath.Abs(path)
		directory, err := filepath.EvalSymlinks(filepath.Dir(abs))
		if err != nil {
			return "", "", err
		}
		return filesys.ConfirmedDir(directory), filepath.Base(abs), nil
	}
	return fs.FileSystem.CleanedAbs(path)
}

func (fs standIns) ReadFile(path string) ([]byte, error) {
	if fs.standIn(path) {
		abs, _ := filepath.Abs(path)
		fs.missing[abs] = true
		return []byte{}, nil
	}
	data, err := fs.FileSystem.ReadFile(path)
	if err != nil || !fs.dropReplacements || !isKustomizationFile(path) {
		return data, err
	}
	node, err := kyaml.Parse(string(data))
	if err != nil {
		return data, nil
	}
	if _, err := node.Pipe(kyaml.Clear("replacements")); err != nil {
		return data, nil
	}
	text, err := node.String()
	if err != nil {
		return data, nil
	}
	return []byte(text), nil
}

func isKustomizationFile(path string) bool {
	for _, name := range konfig.RecognizedKustomizationFileNames() {
		if filepath.Base(path) == name {
			return true
		}
	}
	return false
}

func kustomize(r request) fact {
	out, err := kustomizeOn(r, func(disk filesys.FileSystem) filesys.FileSystem { return disk })
	if err == nil {
		return out
	}
	// It does not render from the checkout alone: render it again with
	// the files its user creates read as empty, then also without the
	// replacements copying values out of them.
	for _, drop := range []bool{false, true} {
		missing := map[string]bool{}
		standIn, retried := kustomizeOn(r, func(disk filesys.FileSystem) filesys.FileSystem {
			return standIns{disk, missing, drop}
		})
		if retried != nil || len(missing) == 0 {
			continue
		}
		for path := range missing {
			if rel, ok := inside(path); ok {
				standIn.Missing = append(standIn.Missing, rel)
			}
		}
		sort.Strings(standIn.Missing)
		standIn.DroppedReplacements = drop
		return standIn
	}
	return fact{Kind: "error", Request: r, Message: err.Error()}
}

func kustomizeOn(r request, wrap func(filesys.FileSystem) filesys.FileSystem) (fact, error) {
	options := krusty.MakeDefaultOptions()
	options.LoadRestrictions = kusttypes.LoadRestrictionsRootOnly
	options.PluginConfig = kusttypes.DisabledPluginConfig()
	disk := recording{filesys.MakeFsOnDisk(), map[string]bool{}}
	resources, err := krusty.MakeKustomizer(options).Run(wrap(disk), filepath.Join(root, r.Directory))
	if err != nil {
		return fact{}, err
	}
	text, err := resources.AsYaml()
	if err != nil {
		return fact{}, err
	}
	out := fact{Kind: "manifests", Request: r, Manifests: string(text)}
	for path := range disk.read {
		abs, err := filepath.Abs(path)
		if err != nil {
			continue
		}
		if rel, ok := inside(abs); ok {
			out.Inputs = append(out.Inputs, rel)
		}
	}
	sort.Strings(out.Inputs)
	return out, nil
}

func fileExists(path string) bool {
	info, err := os.Stat(path)
	return err == nil && !info.IsDir()
}

func main() {
	log.SetOutput(io.Discard)
	logrus.SetOutput(io.Discard)
	root, _ = filepath.Abs(os.Args[1])
	scanner := bufio.NewScanner(os.Stdin)
	scanner.Buffer(make([]byte, 1<<20), 1<<24)
	for scanner.Scan() {
		var r request
		if err := json.Unmarshal(scanner.Bytes(), &r); err != nil {
			emit(fact{Kind: "error", Message: err.Error()})
			continue
		}
		switch r.Kind {
		case "compose":
			for _, f := range composeDirectory(r) {
				emit(f)
			}
		case "helm":
			emit(helm(r))
		case "kustomize":
			emit(kustomize(r))
		default:
			emit(fact{Kind: "error", Request: r, Message: "unknown kind " + r.Kind})
		}
	}
}
