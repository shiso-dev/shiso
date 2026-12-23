package discover

import (
	"bufio"
	"errors"
	"os"
	"slices"
	"strconv"
	"strings"
)

// maxPorts is how many ports of one service are sent.
const maxPorts = 64

// hears are the addresses, as /proc/net writes them, at which a program may get what a proxy on this
// server sends to 127.0.0.1 or localhost. A service has a port when it listens at one of the true ones;
// at the others only somebody else's listener counts.
var hears = map[string]bool{
	"00000000":                         true,  // 0.0.0.0
	"0100007F":                         true,  // 127.0.0.1
	"00000000000000000000000000000000": true,  // ::
	"00000000000000000000000001000000": false, // ::1
	"0000000000000000FFFF000000000000": false, // 0.0.0.0 and 127.0.0.1 as IPv6
	"0000000000000000FFFF00000100007F": false,
}

type listener struct {
	port int64
	user string
	has  bool
}

// listeners are the TCP listeners of this server that its loopback reaches, of every user.
func listeners(env Env) ([]listener, error) {
	var out []listener
	for _, name := range []string{"net/tcp", "net/tcp6"} {
		f, err := env.Proc(name)
		if errors.Is(err, os.ErrNotExist) && name == "net/tcp6" {
			continue // no IPv6 here
		} else if err != nil {
			return nil, err
		}
		lines := bufio.NewScanner(f)
		for lines.Scan() {
			// sl, local address, remote address, state, queues, timer, retransmits, user
			c := strings.Fields(lines.Text())
			if len(c) < 8 || c[3] != "0A" { // LISTEN
				continue
			}
			address, hex, _ := strings.Cut(c[1], ":")
			port, err := strconv.ParseInt(hex, 16, 32)
			if has, known := hears[address]; known && err == nil {
				out = append(out, listener{port, c[7], has})
			}
		}
		err = lines.Err()
		f.Close()
		if err != nil {
			return nil, err
		}
	}
	return out, nil
}

// portsOf are the ports that belong to the user of this process and to nobody else. The user is all
// that /proc tells about a listener. Root gets none: Docker's listeners for its containers are root's too.
func portsOf(env Env, pid int64, all []listener) ([]any, error) {
	f, err := env.Proc(strconv.FormatInt(pid, 10) + "/status")
	if err != nil {
		return nil, err
	}
	defer f.Close()
	user := ""
	lines := bufio.NewScanner(f)
	for lines.Scan() {
		if c := strings.Fields(lines.Text()); len(c) > 2 && c[0] == "Uid:" {
			user = c[2] // the effective one, which its sockets have
		}
	}
	if user == "" {
		return nil, errors.New("the process has no user")
	}
	mine, others := map[int64]bool{}, map[int64]bool{}
	for _, l := range all {
		if l.user != user || user == "0" {
			others[l.port] = true
		} else if l.has {
			mine[l.port] = true
		}
	}
	ports := []int64{}
	for p := range mine {
		if !others[p] {
			ports = append(ports, p)
		}
	}
	slices.Sort(ports)
	out := []any{}
	for _, p := range ports[:min(len(ports), maxPorts)] {
		out = append(out, p)
	}
	return out, nil
}
