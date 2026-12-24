// Package secrets hands a job on this server the values it needs to know, from the agent's memory to the
// job's: through a socket in the job's request folder, once, and never through a file, a unit property, a
// command line or the journal. Both ends ask the kernel who is at the other one (SO_PEERCRED).
//
// What it cannot do: everything that runs as the job's user could ask in the job's place. A job whose
// secrets that user may not have needs a user of its own.
package secrets

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/user"
	"path/filepath"
	"strconv"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// Name is the socket's in the request folder. It cannot name the run: systemd gives a run its number when it
// starts, and the socket is there before. A unit has one run at a time.
const Name = "secrets"

const maxAnswer = 1 << 20 // 16 values of 8 KB, each byte as an escape of six

// limit is how long the agent waits for the job, and how long the job waits for the agent.
var limit = 60 * time.Second

// Give is the agent's end. It opens the socket, calls start, which starts the job's unit, and answers the
// first connection of the job's user, which may come before start returns. runsAs is the unit's User as
// systemd says it, "" for root. The socket is gone when Give returns. A caller makes sure that no run is on
// before it asks SHISO: a job that runs already does not ask again.
func Give(ctx context.Context, folder, runsAs string, values map[string]string, start func(context.Context) error) error {
	uid, err := uidOf(runsAs)
	if err != nil {
		return err
	}
	text, err := json.Marshal(values)
	if err != nil {
		return errors.New("the secrets cannot be written as JSON")
	}
	path := filepath.Join(folder, Name)
	os.Remove(path) // of an agent that was killed
	ln, err := net.Listen("unix", path)
	if err != nil {
		return err
	}
	defer ln.Close() // removes the socket too
	// The agent cannot give the socket to the job's group. The folder lets only that group in, and answer
	// only the job's user.
	if err := os.Chmod(path, 0o666); err != nil {
		return err
	}
	if err := ln.(*net.UnixListener).SetDeadline(time.Now().Add(limit)); err != nil {
		return err
	}
	defer context.AfterFunc(ctx, func() { ln.Close() })()
	given := make(chan error, 1)
	go func() { given <- answer(ctx, ln, uid, text) }()
	if err := start(ctx); err != nil {
		ln.Close()
		<-given
		return err
	}
	if err := <-given; err != nil {
		return errors.Join(ctx.Err(), err)
	}
	return nil
}

// answer writes the text to the first caller with this uid. Any other gets nothing and changes nothing.
func answer(ctx context.Context, ln net.Listener, uid uint32, text []byte) error {
	for {
		c, err := ln.Accept()
		if err != nil {
			return errors.New("the job did not ask for its secrets in time")
		}
		if who, err := helper.PeerCred(c); err != nil || who.UID != uid {
			c.Close()
			continue
		}
		c.SetDeadline(time.Now().Add(limit))
		defer context.AfterFunc(ctx, func() { c.Close() })()
		_, err = c.Write(text)
		if errors.Join(err, c.Close()) != nil {
			return errors.New("the job did not take its secrets")
		}
		return nil
	}
}

// Take is the job's end: it asks the agent, a user of this server, for the values with exactly these names.
// An answer with any other name is refused whole: a job may hand its values on as environment, where a name
// can say what is run. The folder belongs to the agent, and the job may be root's, so whatever else lies
// there is not opened, not read and not named.
func Take(folder, agent string, names ...string) (map[string]string, error) {
	uid, err := uidOf(agent)
	if err != nil {
		return nil, err
	}
	// O_PATH opens nothing: no link is followed, no pipe is waited for. The connection then goes to what was
	// looked at, whatever has the name by now.
	fd, err := unix.Open(filepath.Join(folder, Name), unix.O_PATH|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("no secrets for this job: %w", err)
	}
	defer unix.Close(fd)
	var st unix.Stat_t
	if err := unix.Fstat(fd, &st); err != nil || st.Mode&unix.S_IFMT != unix.S_IFSOCK {
		return nil, errors.New("no secrets for this job: there is something else than a socket")
	}
	c, err := net.DialTimeout("unix", "/proc/self/fd/"+strconv.Itoa(fd), limit)
	if err != nil {
		return nil, errors.New("no secrets for this job: nobody answers")
	}
	defer c.Close()
	if who, err := helper.PeerCred(c); err != nil || who.UID != uid {
		return nil, fmt.Errorf("no secrets for this job: the socket is not of the user %s", agent)
	}
	c.SetDeadline(time.Now().Add(limit))
	text, err := io.ReadAll(io.LimitReader(c, maxAnswer+1))
	var values map[string]string
	if err != nil || len(text) > maxAnswer || json.Unmarshal(text, &values) != nil || len(values) == 0 {
		return nil, errors.New("no secrets for this job: the answer is cut or not what the agent writes")
	}
	for _, name := range names {
		if values[name] == "" {
			return nil, fmt.Errorf("no secrets for this job: the answer lacks %s", name)
		}
	}
	if len(values) != len(names) {
		return nil, errors.New("no secrets for this job: the answer has a name the job does not know")
	}
	return values, nil
}

func uidOf(name string) (uint32, error) {
	if name == "" {
		return 0, nil
	}
	u, err := user.Lookup(name)
	if err != nil {
		return 0, err
	}
	n, err := strconv.ParseUint(u.Uid, 10, 32)
	return uint32(n), err
}
