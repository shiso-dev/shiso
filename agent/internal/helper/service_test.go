package helper

import (
	"context"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// showPrelude answers the helper's `systemctl show` with the requested name as its own Id and only name.
const showPrelude = `if [ "$3" = show ]; then u=; for a in "$@"; do u=$a; done; printf 'Id=%s\nNames=%s\n' "$u" "$u"; exit 0; fi
`

func svcCtl(t *testing.T, systemctlBody string, units, containers []string, dockerSock string) serviceCtl {
	t.Helper()
	sc := fakeSystemctl(t, showPrelude+systemctlBody)
	return serviceCtl{allowUnits: units, allowContainers: containers, systemctl: sc, dockerSock: dockerSock}
}

// The refusal list wins over allow_units, for every name on it, in every spelling the list covers.
func TestRefusalListBeatsAllowUnits(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "ran")
	refused := []string{
		"sshd.service", "ssh.service", "cron.service", "crond.service", "dbus.service", "dbus-broker.service",
		"systemd.service", "systemd-logind.service", "systemd-journald.service", "docker.service",
		"containerd.service", "shiso-agent.service", "shiso-agent-helper.service", "shiso-agent-x.service",
		"firewalld.service", "ufw.service", "nftables.service", "iptables.service", "NetworkManager.service",
		"networking.service", "wg-quick.service", "cloudflared.service", "tailscaled.service", "openvpn.service",
		"openvpn-client.service", "dropbear.service",
	}
	ctl := svcCtl(t, "touch "+marker, refused, nil, "")
	for _, u := range refused {
		for _, typ := range []string{TypeServiceRestart, TypeServiceStart, TypeServiceStop} {
			if resp := ctl.run(context.Background(), Request{Type: typ, Unit: u}); resp.OK || resp.Error != CodeRefused {
				t.Errorf("%s %s: %+v", typ, u, resp)
			}
		}
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("systemctl ran for a refused unit")
	}
}

func TestConfigRefusesARefusalListedUnitAtStart(t *testing.T) {
	if _, err := ParseConfig(`allow_units = ["odoo.service", "sshd.service"]`); err == nil {
		t.Fatal("a refusal-listed unit in allow_units must stop the helper at start")
	}
	c, err := ParseConfig(`allow_units = ["odoo.service", "odoo-17.service"]` + "\n" + `allow_containers = ["acme-odoo-1"]`)
	if err != nil || len(c.AllowUnits) != 2 || len(c.AllowContainers) != 1 {
		t.Fatalf("%+v %v", c, err)
	}
	if d, _ := ParseConfig(``); len(d.AllowUnits) != 0 || len(d.AllowContainers) != 0 {
		t.Fatal("default is no units and no containers")
	}
	for _, bad := range []string{`allow_units = ["odoo@1.service"]`, `allow_units = ["od*.service"]`, `allow_units = ["../x.service"]`,
		`allow_units = ["-x.service"]`, `allow_units = ["odoo.service.d"]`} {
		if _, err := ParseConfig(bad); err == nil {
			t.Errorf("%s should not parse", bad)
		}
	}
}

func TestUnitNotInAllowUnitsIsRefusedAndNothingRuns(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "ran")
	ctl := svcCtl(t, "touch "+marker, []string{"odoo.service"}, nil, "")
	bad := []string{"other.service", "odoo.service ", "odoo*.service", "-odoo.service", "odoo@1.service", "a%i.service", "../odoo.service", "odoo..service.service", "Odoo.service", ""}
	for _, u := range bad {
		if resp := ctl.run(context.Background(), Request{Type: TypeServiceRestart, Unit: u}); resp.OK || resp.Error != CodeRefused {
			t.Errorf("%q: %+v", u, resp)
		}
	}
	// no extra fields may ride along
	for _, req := range []Request{
		{Type: TypeServiceRestart, Unit: "odoo.service", Path: "/x"},
		{Type: TypeServiceRestart, Unit: "odoo.service", Container: "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"},
		{Type: TypeServiceRestart, Unit: "odoo.service", Properties: []string{"Id"}},
		{Type: TypeServiceRestart, Unit: "odoo.service", Method: "POST"},
	} {
		if resp := ctl.run(context.Background(), req); resp.OK || resp.Error != CodeRefused {
			t.Errorf("%+v: %+v", req, resp)
		}
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("systemctl ran for a refused request")
	}
}

func TestServiceActionRunsOneFixedArgv(t *testing.T) {
	ctl := svcCtl(t, `for a in "$@"; do echo "arg:$a"; done`, []string{"odoo.service"}, nil, "")
	for action, verb := range map[string]string{TypeServiceRestart: "restart", TypeServiceStart: "start", TypeServiceStop: "stop"} {
		resp := ctl.run(context.Background(), Request{Type: action, Unit: "odoo.service"})
		if !resp.OK {
			t.Fatalf("%s: %+v", action, resp)
		}
		want := "arg:--no-pager\narg:--no-ask-password\narg:--no-block\narg:" + verb + "\narg:--\narg:odoo.service\n"
		if string(resp.Data) != "" && string(resp.Data) != want {
			t.Errorf("%s argv %q", action, resp.Data)
		}
	}
	failing := svcCtl(t, `echo secret >&2; exit 5`, []string{"odoo.service"}, nil, "")
	if resp := failing.run(context.Background(), Request{Type: TypeServiceStop, Unit: "odoo.service"}); resp.OK || resp.Error != CodeUnavailable || strings.Contains(resp.Message, "secret") {
		t.Errorf("failing: %+v", resp)
	}
}

func TestContainerActionIsAFixedPostOfAnAdoptedContainer(t *testing.T) {
	f := startEngine(t, map[string]string{"acme-odoo-1": idA}, noContent)
	ctl := svcCtl(t, "exit 1", nil, []string{"acme-odoo-1"}, f.socket)
	for typ, verb := range map[string]string{TypeDockerRestart: "restart", TypeDockerStart: "start", TypeDockerStop: "stop"} {
		resp := ctl.run(context.Background(), Request{Type: typ, Container: "acme-odoo-1"})
		if !resp.OK || resp.Status != 204 {
			t.Fatalf("%s: %+v", typ, resp)
		}
		got := f.requests()
		want := "POST /containers/" + idA + "/" + verb
		if verb != "start" {
			want += "?t=10" // Docker's own stop timeout, below the helper's 20 s limit (review F5)
		}
		if got[len(got)-1] != want {
			t.Errorf("%s sent %q", typ, got[len(got)-1])
		}
	}
	n := len(f.requests())
	for _, req := range []Request{{Type: TypeDockerRestart, Container: "acme-odoo-1", Path: "/x"}, {Type: TypeDockerRestart, Container: "acme-odoo-1", Unit: "odoo.service"}} {
		if resp := ctl.run(context.Background(), req); resp.OK || resp.Error != CodeRefused {
			t.Errorf("%+v: %+v", req, resp)
		}
	}
	if len(f.requests()) != n {
		t.Fatal("Docker was reached for a refused container")
	}
}

func TestContainerEngineAnswers(t *testing.T) {
	for status, want := range map[int]string{304: "", 404: CodeNotFound, 409: CodeUnavailable, 500: CodeUnavailable} {
		f := startEngine(t, map[string]string{"acme-odoo-1": idA}, func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(status) })
		resp := svcCtl(t, "exit 1", nil, []string{"acme-odoo-1"}, f.socket).run(context.Background(), Request{Type: TypeDockerStart, Container: "acme-odoo-1"})
		if want == "" && !resp.OK || want != "" && resp.Error != want {
			t.Errorf("%d: %+v", status, resp)
		}
	}
}

// There is no generic request: the set of types is fixed, and a made-up generic one is unknown.
func TestNoGenericRestartWriteOrCommandRequest(t *testing.T) {
	srv := &Server{}
	for _, typ := range []string{"systemd.restart", "service.restart", "systemd.start", "command.run", "file.write", "docker.post",
		"docker.exec", "docker.kill", "docker.rm", "odoo_service.reload", "odoo_service.enable", "odoo_service.", "Odoo_Service.restart"} {
		resp := srv.dispatch(context.Background(), Request{Type: typ, Unit: "odoo.service"})
		if resp.OK || resp.Message != "unknown request type" {
			t.Errorf("%s: %+v", typ, resp)
		}
	}
	for _, typ := range []string{TypeServiceRestart, TypeServiceStart, TypeServiceStop, TypeDockerRestart, TypeDockerStart, TypeDockerStop} {
		if resp := srv.dispatch(context.Background(), Request{Type: typ}); resp.Message == "unknown request type" {
			t.Errorf("%s is not dispatched", typ)
		}
	}
}

// Review F2: the refusal is checked on the unit systemd resolves, not only on the spelling.
func TestRefusalListAppliesToTheUnitSystemdResolves(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "ran")
	body := `if [ "$3" = show ]; then
case "$6" in
dbus-org.freedesktop.login1.service) printf 'Id=systemd-logind.service\nNames=systemd-logind.service dbus-org.freedesktop.login1.service\n';;
login-alias.service) printf 'Id=odoo-real.service\nNames=odoo-real.service login-alias.service\n';;
odoo-two-names.service) printf 'Id=odoo-two-names.service\nNames=odoo-two-names.service sshd.service\n';;
broken.service) printf 'Names=broken.service\n';;
sshd.service.service) printf 'Id=sshd.service\nNames=sshd.service\n';;
*) printf 'Id=%s\nNames=%s\n' "$6" "$6";;
esac; exit 0; fi
touch ` + marker
	units := []string{"dbus-org.freedesktop.login1.service", "login-alias.service", "odoo-two-names.service", "broken.service", "sshd.service.service"}
	ctl := serviceCtl{allowUnits: append([]string{"odoo.service"}, units...), systemctl: fakeSystemctl(t, body)}
	for _, u := range units {
		if resp := ctl.run(context.Background(), Request{Type: TypeServiceStop, Unit: u}); resp.OK || resp.Error != CodeRefused {
			t.Errorf("%s: %+v", u, resp)
		}
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("systemctl acted on an alias of a refused unit")
	}
	if resp := ctl.run(context.Background(), Request{Type: TypeServiceStop, Unit: "odoo.service"}); !resp.OK {
		t.Fatalf("a plain unit must still work: %+v", resp)
	}
	if _, err := os.Stat(marker); err != nil {
		t.Fatal("the allowed unit was not acted on")
	}
}

// A unit that SHISO made as a job is started and nothing else, whatever allow_units says: a stop could
// cut a restore or a file write in half. Of SHISO's other units only a staging copy's Odoo is a service.
func TestAJobIsOnlyEverStarted(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "ran")
	allow := []string{"odoo.service", "shiso-job-backup-acme-prod.service", "shiso-copy-12.service", "shiso-other.service",
		"shiso-job-backup.service", "shiso-job-Backup-x.service", "shiso-job-backup-X.service", "shiso-copy-.service", "shiso-web.service"}
	ctl := svcCtl(t, `echo "$4 $6" >>`+marker, allow, nil, "")
	allowed := map[string]bool{"start shiso-job-backup-acme-prod.service": true}
	for _, verb := range []string{"restart", "start", "stop"} {
		allowed[verb+" odoo.service"], allowed[verb+" shiso-copy-12.service"] = true, true
	}
	for typ, verb := range map[string]string{TypeServiceRestart: "restart", TypeServiceStart: "start", TypeServiceStop: "stop"} {
		for _, u := range allow {
			resp := ctl.run(context.Background(), Request{Type: typ, Unit: u})
			if want := allowed[verb+" "+u]; resp.OK != want || !want && resp.Error != CodeRefused {
				t.Errorf("%s %s: %+v", verb, u, resp)
			}
		}
	}
	ran, _ := os.ReadFile(marker)
	if got := strings.Count(string(ran), "\n"); got != len(allowed) {
		t.Errorf("systemctl ran %d times, want %d:\n%s", got, len(allowed), ran)
	}

	// A job that is another name of an allowed service must not be stopped through it.
	two := serviceCtl{allowUnits: []string{"odoo.service"}, systemctl: fakeSystemctl(t,
		`if [ "$3" = show ]; then printf 'Id=odoo.service\nNames=odoo.service shiso-job-deploy-x.service\n'; exit 0; fi; touch `+marker+`2`)}
	if resp := two.run(context.Background(), Request{Type: TypeServiceStop, Unit: "odoo.service"}); resp.OK || resp.Error != CodeRefused {
		t.Errorf("a job stopped through another name: %+v", resp)
	}
	if _, err := os.Stat(marker + "2"); err == nil {
		t.Error("systemctl acted on it")
	}

	// A list that an older helper started with must not stop a newer one, nor the other way round.
	if c, err := ParseConfig(`allow_units = ["shiso-other.service", "shiso-job-backup-acme-prod.service"]`); err != nil || len(c.AllowUnits) != 2 {
		t.Errorf("%+v %v", c, err)
	}
}
