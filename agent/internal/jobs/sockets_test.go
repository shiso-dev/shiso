package jobs

import (
	"strings"
	"testing"
)

// Two listening sockets with one path are two servers, of which only one has its file here.
func TestTwoListeningSocketsWithOnePath(t *testing.T) {
	const path = "/run/postgresql/.s.PGSQL.5432"
	// a connection that was taken keeps the path of the server's socket, and does not listen
	connected := "0000000000000000: 00000003 00000000 00000000 0001 03  1240 " + path + "\n"
	w := newWorld(t)
	w.write("/proc/net/unix", "x\n"+unixSocket(path)+connected+connected)
	if out := w.mustAllow(argsOf()); strings.Contains(out, "cannot be found here") {
		t.Errorf("connections are taken for servers:\n%s", out)
	}
	w = newWorld(t)
	w.write("/proc/net/unix", "x\n"+unixSocket(path)+unixSocket(path))
	out := w.mustAllow(argsOf())
	if strings.Count(out, "cannot be found here") != 1 || !strings.Contains(out, "port 5432") {
		t.Errorf("%s", out)
	}
	w.refuses("without a person", "cannot be found here", staging())
}
