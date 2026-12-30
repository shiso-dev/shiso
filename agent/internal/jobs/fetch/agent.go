package fetch

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/binary"
	"io"
	"net"
	"os/exec"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

const addKey, agentDone = 17, 6 // ssh-agent's protocol: "add identity" and "success"

// parseKey reads an unencrypted Ed25519 key in OpenSSH's file format and gives the fields that ssh-agent takes.
func parseKey(text string) ([]byte, error) {
	lines := strings.Split(strings.TrimSpace(text), "\n")
	if len(lines) < 3 || !strings.Contains(lines[0], "OPENSSH PRIVATE KEY") || !strings.Contains(lines[len(lines)-1], "OPENSSH PRIVATE KEY") {
		return nil, fail(badKey)
	}
	data, err := base64.StdEncoding.DecodeString(strings.Join(lines[1:len(lines)-1], ""))
	data, found := bytes.CutPrefix(data, []byte("openssh-key-v1\x00"))
	head, data := fields(data, 3) // cipher, and how the passphrase becomes its key
	if err != nil || !found || head == nil || string(head[0]) != "none" || len(data) < 4 {
		return nil, fail(badKey)
	}
	both, _ := fields(data[4:], 2) // after the number of keys: the public and the private half
	if both == nil || len(both[1]) < 8 {
		return nil, fail(badKey)
	}
	key, _ := fields(both[1][8:], 3) // after two equal check numbers
	if key == nil || string(key[0]) != "ssh-ed25519" || len(key[1]) != 32 || len(key[2]) != 64 {
		return nil, fail(badKey)
	}
	var message []byte
	for _, f := range append(key, nil) { // and an empty comment
		message = append(binary.BigEndian.AppendUint32(message, uint32(len(f))), f...)
	}
	return message, nil
}

// fields takes n strings in SSH's form, a length and the bytes; nil when they are not there.
func fields(data []byte, n int) (found [][]byte, rest []byte) {
	for range n {
		if len(data) < 4 || uint64(binary.BigEndian.Uint32(data)) > uint64(len(data)-4) {
			return nil, nil
		}
		length := binary.BigEndian.Uint32(data)
		found, data = append(found, data[4:4+length]), data[4+length:]
	}
	return found, data
}

// withAgent runs f while an ssh-agent of its own knows the key. The key is in no file, and the agent ends with f.
func withAgent(ctx context.Context, programs, work, key string, f func(socket string) error) error {
	message, err := parseKey(key)
	if err != nil {
		return err
	}
	socket := work + "/agent"
	cmd := exec.Command(find(programs, "ssh-agent"), "-D", "-a", socket)
	cmd.Dir, cmd.Env = work, append(environment[:len(environment):len(environment)], "HOME="+work, "PATH="+programs)
	if err := start(cmd); err != nil {
		return fail(failed)
	}
	defer func() {
		end(cmd)
		cmd.Wait()
		waited(cmd)
	}()
	if err := giveKey(ctx, socket, cmd.Process.Pid, message); err != nil {
		return err
	}
	return f(socket)
}

// giveKey tells the agent the key over its socket. ssh-add would do the same, but for that moment the key would lie in a
// process that others of the same user may look into. Those others can also listen in the agent's place: the key goes out
// only when the listener is the agent that was started.
func giveKey(ctx context.Context, socket string, pid int, key []byte) error {
	var c net.Conn
	for end := time.Now().Add(10 * time.Second); ; {
		var err error
		if c, err = net.Dial("unix", socket); err == nil {
			break
		}
		select {
		case <-ctx.Done():
			return context.Cause(ctx)
		case <-time.After(10 * time.Millisecond):
			if time.Now().After(end) {
				return fail(failed)
			}
		}
	}
	defer c.Close()
	if who, err := helper.PeerCred(c); err != nil || int(who.PID) != pid {
		return fail(failed)
	}
	c.SetDeadline(time.Now().Add(10 * time.Second))
	message := append([]byte{addKey}, key...)
	if _, err := c.Write(append(binary.BigEndian.AppendUint32(nil, uint32(len(message))), message...)); err != nil {
		return fail(failed)
	}
	answer := make([]byte, 5)
	if _, err := io.ReadFull(c, answer); err != nil || answer[4] != agentDone {
		return fail(badKey)
	}
	return nil
}
