// Package statement checks the orders SHISO signs for one environment, or for a service of the whole server
// (docs/protocol/statement-v1.md) on the server, without SHISO: who signed, for which server and
// environment, how it was approved, until when, and that it is newer than the last one. What an
// order names on the disk (releases, packages, odoo.conf, the backup) is for the job to compare.
package statement

import (
	"bytes"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"path"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/release"
)

const (
	// Prefix stands before the text that is signed, so a signature of anything else is no order.
	Prefix = "shiso-statement-v1\n"
	// MaxBytes is the size of the largest text that is read or signed.
	MaxBytes = 64 << 10

	maxAhead   = 70 * time.Minute // for the end and the number: SHISO signs for 60 minutes; the rest is for clocks that differ
	timeFormat = "2006-01-02T15:04:05Z"

	maxUpdateMinutes = 24 * 60

	production = "production"
	byRule     = "rule"
	withCode   = "person_with_code"

	// The kinds of orders, which a job names in Server.Takes.
	KindDeploy = "deploy"
	KindSetup  = "setup"

	partDeploy, partBackup, partRestoreTest, partService = "deploy", "backup", "restoretest", "service"
)

var (
	ErrNoKey            = &release.Refusal{Code: "no_key", Msg: "this server has no valid approval key"}
	ErrBadSignature     = &release.Refusal{Code: "bad_signature", Msg: "the signature of the order does not verify"}
	ErrBadStatement     = &release.Refusal{Code: "bad_statement", Msg: "the order is not valid"}
	ErrWrongOrder       = &release.Refusal{Code: "wrong_order", Msg: "this job does not take an order of this kind"}
	ErrWrongServer      = &release.Refusal{Code: "wrong_server", Msg: "the order is for another server or agent"}
	ErrWrongEnvironment = &release.Refusal{Code: "wrong_environment", Msg: "the order is for another environment or service"}
	ErrWrongDatabase    = &release.Refusal{Code: "wrong_database", Msg: "the order names a database that this server does not let SHISO change: run the command again"}
	ErrWrongKind        = &release.Refusal{Code: "wrong_kind", Msg: "the kind of the environment has changed: run the command again"}
	ErrExpired          = &release.Refusal{Code: "expired", Msg: "the order has expired: if it is new, compare the clocks"}
	ErrTooFarAhead      = &release.Refusal{Code: "too_far_ahead", Msg: "the order ends too far in the future: compare the clocks"}
	ErrNumberAhead      = &release.Refusal{Code: "number_ahead", Msg: "the number of the order is too far in the future: compare the clocks"}
	ErrOldNumber        = &release.Refusal{Code: "old_number", Msg: "a newer order was already accepted here"}
	ErrCodeRequired     = &release.Refusal{Code: "code_required", Msg: "this environment needs a person with the code"}
	ErrRuleRefused      = &release.Refusal{Code: "rule_refused", Msg: "this change needs a person"}
	ErrWrongRelease     = &release.Refusal{Code: "wrong_release", Msg: "another release runs than the one the order replaces"}
	ErrEnterprise       = &release.Refusal{Code: "enterprise_refused", Msg: "this server does not take Odoo Enterprise from SHISO"}
)

// Server is what the server knows itself, read from files that only root can write. A field that
// was not filled in refuses, with four exceptions that the caller must get right: LastNumber 0,
// Current nil, Current.Packages nil and Current.Enterprise nil all say "none". A record that cannot
// be read, or lacks one of them, is an error of the caller.
type Server struct {
	Keys  string // the approval key, or two with a comma between (release.ParseKeys)
	Takes string // the one kind of order that the asking job acts on
	// ForServer: the order is asked for a service of the whole server. Only then is Environment 0 a fact.
	ForServer       bool
	AgentID         string
	MachineID       string
	Environment     int64
	EnvironmentKind string
	Service         string   // "systemd:<unit>" or "docker:<container>"
	Databases       []string // those of this environment; an order names no other
	// Separate: this service's system user and database login reach no other environment.
	Separate     bool
	AcceptsRules bool
	// LastNumber is the number of the last order accepted for this environment, of any kind, or the lowest that
	// the server takes when that is higher; 0: none yet.
	LastNumber int64
	Current    *Current // the release that runs now; nil: none
}

// Current is the release that runs now, from the record the server wrote when it was placed.
type Current struct {
	Name       string
	Packages   []Package
	Enterprise *Enterprise
}

// Statement is one order. Every field is signed; the job takes nothing from anywhere else.
type Statement struct {
	Version         int    `json:"version"`
	Kind            string `json:"kind"`
	Number          int64  `json:"number"`
	AgentID         string `json:"agent_id"`
	MachineID       string `json:"machine_id"`
	Environment     int64  `json:"environment"`
	EnvironmentKind string `json:"environment_kind"`
	Service         string `json:"service"`
	Authority       string `json:"authority"`
	ApprovedBy      string `json:"approved_by"`
	OperationID     string `json:"operation_id"`
	PlanDigest      string `json:"plan_digest"`
	ExpiresAt       string `json:"expires_at"`
	// One member for each kind, named like it. Another kind adds its member here, its checks to
	// `kinds` and its form to docs/protocol/schemas/statement.json.
	Deploy *Deploy `json:"deploy,omitempty"`
	Setup  *Setup  `json:"setup,omitempty"`
}

// Setup lets this server work for one part of an environment, or takes that away. It names no folder to write to, no
// user, no group and no command: root finds or makes those itself.
type Setup struct {
	Action string `json:"action"`
	Part   string `json:"part"`
	// Control and Logs are the two ticks as they are afterwards: SHISO may start and stop the service, and read its log.
	Control bool   `json:"control"`
	Logs    bool   `json:"logs"`
	Unit    string `json:"unit"`
	Seen    string `json:"seen"` // the SHA-256 of the text of root's that the person read
	// The member of its part, and no other. The part service has none.
	Deploy      *SetupDeploy      `json:"deploy,omitempty"`
	Backup      *SetupBackup      `json:"backup,omitempty"`
	RestoreTest *SetupRestoreTest `json:"restoretest,omitempty"`
}

type SetupDeploy struct {
	Also         []string `json:"also"`
	Repository   string   `json:"repository"`
	Submodules   []string `json:"submodules"`
	HostKeys     []string `json:"host_keys"`
	AcceptsRules bool     `json:"accepts_rules"`
}

type SetupBackup struct {
	Database       string `json:"database"`
	DatabaseNumber int64  `json:"database_number"` // SHISO's own
}

type SetupRestoreTest struct {
	Code []string `json:"code"` // folders that a person named; they are only read
}

type Deploy struct {
	Direction  string      `json:"direction"`
	Release    Release     `json:"release"`
	Enterprise *Enterprise `json:"enterprise"`
	Packages   []Package   `json:"packages"`
	Modules    []string    `json:"modules"`
	// How long the update of the modules of one database may take; 0 without modules.
	UpdateMinutes int         `json:"update_minutes"`
	Databases     []string    `json:"databases"`
	AddonsPath    *AddonsPath `json:"addons_path"`
	Backups       []Backup    `json:"backups"`
}

type Release struct {
	Name          string  `json:"name"`
	Commit        string  `json:"commit"`
	ContentNumber string  `json:"content_number"`
	Replaces      *string `json:"replaces"`
}

type Enterprise struct {
	Commit        string `json:"commit"`
	ContentNumber string `json:"content_number"`
	OdooVersion   string `json:"odoo_version"`
}

type Package struct {
	File   string `json:"file"`
	SHA256 string `json:"sha256"`
}

type AddonsPath struct {
	Before     []string `json:"before"`
	After      []string `json:"after"`
	FileSHA256 string   `json:"file_sha256"`
}

type Backup struct {
	Database       string `json:"database"`
	ID             string `json:"id"`
	ManifestSHA256 string `json:"manifest_sha256"`
}

// kinds are the orders this build knows: the check of a kind's own part, then what the server's
// facts say about it.
var kinds = map[string]struct {
	form  func(Statement) error
	facts func(Statement, Server) error
}{
	KindDeploy: {deployForm, deployFacts},
	KindSetup:  {setupForm, func(Statement, Server) error { return nil }}, // what it changes is compared with the text that was read
}

// Verify accepts raw only when one of the server's keys signed exactly these bytes, they are one
// complete order, and nothing the server knows speaks against it. It looks at the time once: a run
// that has started may outlast its order.
func Verify(raw []byte, signature string, server Server, now time.Time) (Statement, error) {
	if err := verifySignature(raw, signature, server.Keys); err != nil {
		return Statement{}, err
	}
	s, err := parse(raw)
	if err != nil {
		return Statement{}, err
	}
	if err := commonFacts(s, server, now); err != nil {
		return Statement{}, err
	}
	if err := kinds[s.Kind].facts(s, server); err != nil {
		return Statement{}, err
	}
	return s, nil
}

func verifySignature(raw []byte, signature, keyText string) error {
	keys, err := release.ParseKeys(keyText)
	if err != nil {
		return ErrNoKey
	}
	if len(raw) > MaxBytes {
		return refuse("larger than %d bytes", MaxBytes)
	}
	sig, err := base64.StdEncoding.DecodeString(signature)
	if err != nil || base64.StdEncoding.EncodeToString(sig) != signature { // one spelling only
		return ErrBadSignature
	}
	message := append([]byte(Prefix), raw...)
	if !slices.ContainsFunc(keys, func(k ed25519.PublicKey) bool { return ed25519.Verify(k, message, sig) }) {
		return ErrBadSignature
	}
	return nil
}

func refuse(format string, args ...any) error {
	return fmt.Errorf("%w: %s", ErrBadStatement, fmt.Sprintf(format, args...))
}

// parse reads the one form an order can have. Writing it again must give the same bytes: that
// refuses an unknown, missing, repeated or differently written field, a null where a value belongs,
// a fraction and any other spelling, without a list of them.
func parse(raw []byte) (Statement, error) {
	var s Statement
	if json.Unmarshal(raw, &s) != nil {
		return s, refuse("not the JSON of an order")
	}
	written, err := json.Marshal(s)
	if err != nil {
		return s, refuse("cannot be written again")
	}
	same, err := canonicaljson.Canonicalize(written)
	if err != nil || !bytes.Equal(same, raw) {
		return s, refuse("not exactly the fields of an order, in canonical form")
	}
	// Canonical JSON escapes only control characters, the quote and the backslash. None belongs in
	// a name, and a line break could end one early somewhere else.
	if bytes.ContainsRune(raw, '\\') {
		return s, refuse("a control character, a quote or a backslash")
	}
	if err := commonForm(s); err != nil {
		return s, err
	}
	return s, kinds[s.Kind].form(s)
}

// The same patterns as docs/protocol/schemas/statement.json; the shared vectors hold them together.
var (
	uuidRe       = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)
	machineRe    = regexp.MustCompile(`^[0-9a-f]{32}$`)
	sha256Re     = regexp.MustCompile(`^[0-9a-f]{64}$`)
	commitRe     = regexp.MustCompile(`^([0-9a-f]{40}|[0-9a-f]{64})$`)
	serviceRe    = regexp.MustCompile(`^(systemd:[A-Za-z0-9][A-Za-z0-9._-]{0,199}\.service|docker:[A-Za-z0-9][A-Za-z0-9_.-]{0,199})$`)
	approvedByRe = regexp.MustCompile(`^[a-z][a-z0-9_]{0,31}:[A-Za-z0-9][A-Za-z0-9_.-]{0,126}$`)
	releaseRe    = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$`)
	versionRe    = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z.~+-]{0,63}$`)
	packageRe    = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._+!-]{0,199}\.whl$`)
	moduleRe     = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]{0,99}$`)
	databaseRe   = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$`)
	backupRe     = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,126}$`)
	unitRe       = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,199}\.service$`)
	// PostgreSQL on Debian and Ubuntu: the one service with an @, and only in an order for the server.
	postgresRe = regexp.MustCompile(`^postgresql@[0-9]{2}-[A-Za-z0-9_](\.?[A-Za-z0-9_]){0,62}\.service$`)

	hostName       = `[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?`
	repositoryPath = `[A-Za-z0-9_~][A-Za-z0-9._~-]*(/[A-Za-z0-9_~][A-Za-z0-9._~-]*)*`
	// The three ways to write an address. None starts with a hyphen, holds a password or names a program or a file.
	repositoryRe = regexp.MustCompile(`^([a-z_][a-z0-9_-]{0,31}@` + hostName + `:/?|ssh://[a-z_][a-z0-9_-]{0,31}@` + hostName + `(:[0-9]{1,5})?/|https://` + hostName + `(:[0-9]{1,5})?/)` + repositoryPath + `$`)
	hostKeyRe    = regexp.MustCompile(`^(` + hostName + `|\[` + hostName + `\]:[0-9]{1,5}) ([a-z0-9@.-]{1,64}) ([A-Za-z0-9+/]{16,1000}={0,2})$`)
	folderRe     = regexp.MustCompile(`^(/[A-Za-z0-9_.+@=][A-Za-z0-9_.+@=-]*)+$`)
)

// ValidRepository: an address that Git can take code from.
func ValidRepository(address string) bool {
	return repositoryRe.MatchString(address) && !strings.Contains(address, "..")
}

// ValidHostKey: one line HOST TYPE KEY, as in a known_hosts file. What the key itself says is not looked at.
func ValidHostKey(line string) bool { return hostKeyRe.MatchString(line) }

// ValidFolder: nothing that systemd or a command line could read as more than the full name of one folder.
func ValidFolder(name string) bool { return folderRe.MatchString(name) && path.Clean(name) == name }

type check struct {
	place string
	ok    bool
}

// first is the refusal of the first check that failed. It names the place, never the value.
func first(checks []check) error {
	for _, c := range checks {
		if !c.ok {
			return refuse("%s", c.place)
		}
	}
	return nil
}

func commonForm(s Statement) error {
	_, known := kinds[s.Kind]
	end, err := time.Parse(timeFormat, s.ExpiresAt)
	return first(append(placeForm(s), []check{
		{"version", s.Version == 1},
		{"kind", known},
		{"number", s.Number >= 1},
		{"agent_id", uuidRe.MatchString(s.AgentID)},
		{"machine_id", machineRe.MatchString(s.MachineID)},
		{"authority", slices.Contains([]string{byRule, "person", withCode}, s.Authority)},
		{"approved_by", approvedByRe.MatchString(s.ApprovedBy)},
		{"operation_id", uuidRe.MatchString(s.OperationID)},
		{"plan_digest", sha256Re.MatchString(s.PlanDigest)},
		{"expires_at", err == nil && end.Format(timeFormat) == s.ExpiresAt},
	}...))
}

// placeForm looks at what the order is for.
func placeForm(s Statement) []check {
	return []check{
		{"environment", s.Environment >= 1 || forServer(s)},
		{"environment_kind", slices.Contains([]string{production, "staging", "development"}, s.EnvironmentKind)},
		{"service", serviceRe.MatchString(s.Service) || s.Environment == 0 && postgresRe.MatchString(strings.TrimPrefix(s.Service, "systemd:"))},
	}
}

// forServer: the one order that belongs to no environment. It starts and stops a service that serves the whole server.
func forServer(s Statement) bool {
	return s.Environment == 0 && s.Setup != nil && s.Setup.Part == partService && !s.Setup.Logs && s.EnvironmentKind == production
}

func setupForm(s Statement) error {
	if s.Setup == nil || s.Deploy != nil {
		return refuse("setup")
	}
	o := *s.Setup
	allow := o.Action == "allow"
	return first([]check{
		{"setup.action", allow || o.Action == "remove"},
		{"setup.part", slices.Contains([]string{partDeploy, partBackup, partRestoreTest, partService}, o.Part)},
		// To set up neither of the two ticks is to take both away, and that has one spelling.
		{"setup.control", o.Part != partService || allow == (o.Control || o.Logs)},
		{"setup.unit", s.Service == "systemd:"+o.Unit},
		{"setup.seen", sha256Re.MatchString(o.Seen)},
		{"setup.deploy", (o.Deploy != nil) == (o.Part == partDeploy && allow) && (o.Deploy == nil || o.Deploy.valid(o.Unit))},
		// Also to take one away: an environment has a backup for each database.
		{"setup.backup", (o.Backup != nil) == (o.Part == partBackup) &&
			(o.Backup == nil || databaseRe.MatchString(o.Backup.Database) && o.Backup.DatabaseNumber >= 1)},
		{"setup.restoretest", (o.RestoreTest != nil) == (o.Part == partRestoreTest && allow) &&
			(o.RestoreTest == nil || len(o.RestoreTest.Code) > 0 && ascending(o.RestoreTest.Code, ValidFolder))},
	})
}

// ValidSetup says whether an order could ask for this. A look asks for the same and is signed by nobody, because it
// changes nothing; so it has no text yet that somebody read.
func ValidSetup(environment int64, kind string, o Setup) error {
	if o.Seen != "" {
		return refuse("setup.seen")
	}
	o.Seen = strings.Repeat("0", 64)
	s := Statement{Environment: environment, EnvironmentKind: kind, Service: "systemd:" + o.Unit, Setup: &o}
	return errors.Join(first(placeForm(s)), setupForm(s))
}

func (d SetupDeploy) valid(unit string) bool {
	return d.Also != nil && names(d.Also, unitRe) && !slices.Contains(d.Also, unit) && ValidRepository(d.Repository) &&
		d.Submodules != nil && ascending(d.Submodules, ValidRepository) && d.HostKeys != nil && ascending(d.HostKeys, ValidHostKey)
}

func deployForm(s Statement) error {
	if s.Deploy == nil || s.Setup != nil {
		return refuse("deploy")
	}
	d := *s.Deploy
	return first([]check{
		{"deploy.direction", slices.Contains([]string{"deploy", "go_back", "keep"}, d.Direction)},
		{"deploy.release.name", ValidName(d.Release.Name)},
		{"deploy.release.commit", commitRe.MatchString(d.Release.Commit)},
		{"deploy.release.content_number", ValidNumber(d.Release.ContentNumber)},
		{"deploy.release.replaces", d.Release.Replaces == nil || releaseRe.MatchString(*d.Release.Replaces)},
		{"deploy.enterprise", validEnterprise(d.Enterprise)},
		{"deploy.packages", validPackages(d.Packages)},
		// "all" is not a module: Odoo reads it as every module there is
		{"deploy.modules", d.Modules != nil && names(d.Modules, moduleRe) && !slices.Contains(d.Modules, "all")},
		{"deploy.update_minutes", len(d.Modules) == 0 && d.UpdateMinutes == 0 || len(d.Modules) > 0 && d.UpdateMinutes >= 1 && d.UpdateMinutes <= maxUpdateMinutes},
		{"deploy.databases", d.Databases != nil && names(d.Databases, databaseRe) && (len(d.Databases) > 0 || len(d.Modules) == 0)},
		{"deploy.addons_path", d.AddonsPath == nil || (d.AddonsPath.Before != nil && len(d.AddonsPath.After) > 0 &&
			folders(d.AddonsPath.Before) && folders(d.AddonsPath.After) && sha256Re.MatchString(d.AddonsPath.FileSHA256))},
		{"deploy.backups", d.Backups != nil && !slices.ContainsFunc(d.Backups, func(b Backup) bool {
			return !databaseRe.MatchString(b.Database) || !backupRe.MatchString(b.ID) || !sha256Re.MatchString(b.ManifestSHA256)
		})},
	})
}

// backedUp: no backups, or one of each database of the order, in the same order. It is looked at after the databases
// are known to be this server's, so that an order for another database says that first.
func backedUp(d *Deploy) bool {
	return len(d.Backups) == 0 || slices.EqualFunc(d.Backups, d.Databases, func(b Backup, database string) bool { return b.Database == database })
}

// ValidName: the name of a release, and never a way to another folder.
func ValidName(name string) bool { return releaseRe.MatchString(name) }

// ValidNumber: a content number.
func ValidNumber(number string) bool { return sha256Re.MatchString(number) }

// ValidRelease says whether a server's own record of a release has the values that an order can name.
func ValidRelease(name, commit, number string, packages []Package, enterprise *Enterprise) bool {
	return ValidName(name) && commitRe.MatchString(commit) && ValidNumber(number) && validPackages(packages) && validEnterprise(enterprise)
}

func validPackages(packages []Package) bool {
	files := make([]string, 0, len(packages))
	for _, p := range packages {
		if !sha256Re.MatchString(p.SHA256) {
			return false
		}
		files = append(files, p.File)
	}
	return packages != nil && names(files, packageRe)
}

func validEnterprise(e *Enterprise) bool {
	return e == nil || commitRe.MatchString(e.Commit) && sha256Re.MatchString(e.ContentNumber) && versionRe.MatchString(e.OdooVersion)
}

// folders: a comma would make two of one, because odoo.conf separates them with it.
func folders(list []string) bool {
	return !slices.ContainsFunc(list, func(f string) bool { return f == "" || strings.Contains(f, ",") })
}

// names says whether each is a name, in ascending order, none twice: one list has one spelling.
func names(list []string, re *regexp.Regexp) bool { return ascending(list, re.MatchString) }

func ascending(list []string, valid func(string) bool) bool {
	for i, name := range list {
		if !valid(name) || (i > 0 && list[i-1] >= name) {
			return false
		}
	}
	return true
}

func commonFacts(s Statement, server Server, now time.Time) error {
	end, err := time.Parse(timeFormat, s.ExpiresAt)
	if err != nil {
		return refuse("expires_at")
	}
	setup := s.Kind == KindSetup // it says itself which kind and which service the environment has from now on
	switch {
	case s.Kind != server.Takes:
		return ErrWrongOrder
	case s.AgentID != server.AgentID || s.MachineID != server.MachineID:
		return ErrWrongServer
	case s.Environment != server.Environment || (s.Environment == 0) != server.ForServer || !setup && s.Service != server.Service:
		return ErrWrongEnvironment
	case !setup && s.EnvironmentKind != server.EnvironmentKind:
		return ErrWrongKind
	case !now.Before(end):
		return ErrExpired
	case end.Sub(now) > maxAhead:
		return ErrTooFarAhead
	case NumberAhead(s.Number, now): // or one stolen order could use up every number
		return ErrNumberAhead
	case s.Number <= server.LastNumber:
		return ErrOldNumber
	case s.Authority != withCode && (setup || server.EnvironmentKind == production || !server.Separate):
		return ErrCodeRequired
	case s.Authority == byRule && !server.AcceptsRules:
		return ErrRuleRefused
	}
	return nil
}

// NumberAhead: the number is further ahead of the clock than that of any order that could be signed now. Without a
// clock none is.
func NumberAhead(number int64, now time.Time) bool {
	return !now.IsZero() && number > now.Add(maxAhead).UnixMilli()
}

func deployFacts(s Statement, server Server) error {
	d := s.Deploy
	switch {
	case d.Enterprise != nil: // nothing here checks yet where it comes from
		return ErrEnterprise
	case slices.ContainsFunc(d.Databases, func(name string) bool { return !slices.Contains(server.Databases, name) }):
		return ErrWrongDatabase
	case !backedUp(d):
		return refuse("deploy.backups")
	case !replaces(d.Release.Replaces, server.Current):
		return ErrWrongRelease
	case s.Authority == byRule && !ruleMay(d, server.Current):
		return ErrRuleRefused
	}
	return nil
}

func replaces(name *string, current *Current) bool {
	if name == nil || current == nil {
		return name == nil && current == nil
	}
	return *name == current.Name
}

// ruleMay: a rule only puts new code in place of what runs. Its packages and its Enterprise stay,
// and so does odoo.conf; everything else is for a person.
func ruleMay(d *Deploy, current *Current) bool {
	return current != nil && d.Direction == "deploy" && d.AddonsPath == nil &&
		slices.Equal(d.Packages, current.Packages) && SameEnterprise(d.Enterprise, current.Enterprise)
}

// SameEnterprise leaves out the version text of Odoo: an administrator may have renewed Odoo since,
// and a push keeps the Enterprise that is there.
func SameEnterprise(a, b *Enterprise) bool {
	if a == nil || b == nil {
		return a == nil && b == nil
	}
	return a.Commit == b.Commit && a.ContentNumber == b.ContentNumber
}
