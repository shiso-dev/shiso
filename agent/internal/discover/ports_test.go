package discover

import (
	"fmt"
	"strings"
	"testing"
)

const (
	anyV4, loopV4 = "00000000", "0100007F"
	anyV6         = "00000000000000000000000000000000"
	loopV6        = "00000000000000000000000001000000"
	mappedLoop    = "0000000000000000FFFF00000100007F"
	ownV4         = "0500000A" // 10.0.0.5
)

// tcpLine is one line of /proc/net/tcp or tcp6; state 0A is LISTEN.
func tcpLine(address string, port, uid int, state string) string {
	return fmt.Sprintf("   0: %s:%04X 00000000:0000 %s 00000000:00000000 00:00000000 00000000 %5d        0 31337 1 0000000000000000 100 0 0 10 0\n", address, port, state, uid)
}

const tcpHead = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"

// portHost is a server with one Odoo service, whose process runs as user 105.
func portHost(tcp, tcp6 string) *fakeHost {
	h := newHost()
	h.addUnit("odoo.service", "odoo", 901, "/usr/bin/odoo\x00-c\x00/etc/odoo/odoo.conf\x00")
	h.proc = map[string]string{"901/status": "Name:\todoo\nUid:\t105\t105\t105\t105\nGid:\t9\t9\t9\t9\n", "net/tcp": tcpHead + tcp, "net/tcp6": tcpHead + tcp6}
	return h
}

func listens(t *testing.T, h *fakeHost) any {
	t.Helper()
	return run(t, Systemd, h.env())["units"].(M)["items"].([]any)[0].(M)["listens"]
}

func TestAServiceListensOnlyWhereItsOwnUserDoes(t *testing.T) {
	const node = 1000
	for name, c := range map[string]struct{ tcp, tcp6, want string }{
		"every address and loopback":           {tcpLine(anyV4, 8069, 105, "0A") + tcpLine(loopV4, 8072, 105, "0A"), "", "[8069 8072]"},
		"IPv6 for both":                        {"", tcpLine(anyV6, 8069, 105, "0A"), "[8069]"},
		"both families":                        {tcpLine(anyV4, 8069, 105, "0A"), tcpLine(anyV6, 8069, 105, "0A"), "[8069]"},
		"another program's":                    {tcpLine(loopV4, 3000, node, "0A"), "", "[]"},
		"nothing":                              {"", "", "[]"},
		"one address of the server":            {tcpLine(ownV4, 8069, 105, "0A"), "", "[]"},
		"another program has that one":         {tcpLine(loopV4, 8069, 105, "0A") + tcpLine(ownV4, 8069, node, "0A"), "", "[8069]"},
		"only IPv6 loopback":                   {"", tcpLine(loopV6, 8069, 105, "0A"), "[]"},
		"localhost may be the other one":       {tcpLine(loopV4, 8069, 105, "0A"), tcpLine(loopV6, 8069, node, "0A"), "[]"},
		"the other one has IPv4":               {tcpLine(loopV4, 8069, node, "0A"), tcpLine(anyV6, 8069, 105, "0A"), "[]"},
		"the other one has IPv4 as IPv6":       {"", tcpLine(anyV6, 8069, 105, "0A") + tcpLine(mappedLoop, 8069, node, "0A"), "[]"},
		"a connection is no listener":          {tcpLine(loopV4, 8069, 105, "01"), "", "[]"},
		"another program's connection is none": {tcpLine(anyV4, 8069, 105, "0A") + tcpLine(loopV4, 8069, node, "01"), "", "[8069]"},
		"a line that is not one":               {"x\n" + tcpLine(anyV4, 8069, 105, "0A") + "zz:zz 0A\n", "", "[8069]"},
	} {
		same(t, name, fmt.Sprint(listens(t, portHost(c.tcp, c.tcp6))), c.want)
	}
}

func TestAServiceOfRootOwnsNoPort(t *testing.T) {
	h := portHost(tcpLine(anyV4, 3000, 0, "0A"), "") // it may be Docker's, for a container
	h.proc["901/status"] = "Uid:\t0\t0\t0\t0\n"
	same(t, "root", fmt.Sprint(listens(t, h)), "[]")
}

func TestPortsThatCannotBeReadAreNotSaidToBeNone(t *testing.T) {
	good := tcpLine(anyV4, 8069, 105, "0A")
	h := portHost(good, "")
	delete(h.proc, "net/tcp6") // no IPv6 on this server
	same(t, "without IPv6", fmt.Sprint(listens(t, h)), "[8069]")
	for _, missing := range []string{"net/tcp", "901/status"} {
		h = portHost(good, "")
		delete(h.proc, missing)
		same(t, missing, fmt.Sprint(listens(t, h)), "<nil>")
		same(t, "probe", fmt.Sprint(run(t, Systemd, h.env())["probes"].(M)["cmdline"].(M)["status"]), StatusError)
	}
	same(t, "many ports", fmt.Sprint(len(listens(t, portHost(manyPorts(100), "")).([]any))), "64")
}

func manyPorts(n int) string {
	var b strings.Builder
	for i := range n {
		b.WriteString(tcpLine(anyV4, 9000+i, 105, "0A"))
	}
	return b.String()
}
