package transfer

import (
	"bufio"
	"context"
	"crypto/rand"
	"errors"
	"io"
	"net"
	"os"
	"os/exec"
	"strings"
	"time"
)

const (
	noStore    = 10 // restic's exit code for "there is no store here", from 0.17 on
	mostToRead = 16 << 20
)

// restic asks restic to open a store that is not there. Exit code 10 says that it reached the storage, was let in and
// found nothing: its own way to S3 works from this server. It writes nothing and the password is a made-up one.
func (j Job) restic(ctx context.Context, c *client) error {
	if _, err := os.Stat(j.Restic); err != nil {
		return &failure{word: resticMissing}
	}
	way, stop, err := j.forward(ctx, c.hostPort(), c.address)
	if err != nil {
		return err
	}
	defer stop()
	ctx, cancel := context.WithTimeout(ctx, time.Minute)
	defer cancel()
	store := strings.TrimPrefix(c.folder+"/"+name(), "/")
	cmd := exec.CommandContext(ctx, j.Restic, "-r", "s3:https://"+c.host+"/"+c.bucket+"/"+store, "-o", "s3.bucket-lookup=path", "--no-cache", "cat", "config")
	cmd.WaitDelay = 5 * time.Second
	cmd.Env = c.environment(way, rand.Text())
	var exit *exec.ExitError
	if err := cmd.Run(); !errors.As(err, &exit) || exit.ExitCode() != noStore { // nothing it prints is read
		return &failure{word: resticFailed}
	}
	return nil
}

// environment is restic's whole environment, made from nothing: it finds the storage through the forwarder, and the login
// is in no argument.
func (c *client) environment(way, password string) []string {
	env := []string{"HOME=/nonexistent", "HTTPS_PROXY=http://" + way, "AWS_ACCESS_KEY_ID=" + c.keyID,
		"AWS_SECRET_ACCESS_KEY=" + c.secret, "AWS_DEFAULT_REGION=" + c.region, "RESTIC_PASSWORD=" + password}
	if trust := os.Getenv("SSL_CERT_FILE"); trust != "" {
		env = append(env, "SSL_CERT_FILE="+trust)
	}
	return env
}

func (c *client) hostPort() string {
	if strings.Contains(c.host, ":") {
		return c.host
	}
	return c.host + ":443"
}

// forward opens a proxy on this machine that leads from "CONNECT wanted" to address and nowhere else, so that restic
// reaches the one address that was checked, whatever the name or a redirect says by then. What passes through is
// encrypted from end to end.
func (j Job) forward(ctx context.Context, wanted, address string) (string, func(), error) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return "", nil, err
	}
	ctx, cancel := context.WithCancel(ctx)
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go j.pass(ctx, c, wanted, address)
		}
	}()
	return ln.Addr().String(), func() { cancel(); ln.Close() }, nil
}

func (j Job) pass(ctx context.Context, c net.Conn, wanted, address string) {
	defer c.Close()
	defer context.AfterFunc(ctx, func() { c.Close() })()
	in := bufio.NewReaderSize(c, 8<<10)
	first, err := in.ReadString('\n')
	for line := first; err == nil && line != "\r\n"; {
		var part []byte
		part, err = in.ReadSlice('\n') // a head line that is longer than the buffer ends it
		line = string(part)
	}
	if err != nil {
		return
	}
	if !strings.HasPrefix(first, "CONNECT "+wanted+" HTTP/1.") {
		io.WriteString(c, "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
		return
	}
	far, err := j.Dial(ctx, address)
	if err != nil {
		return
	}
	defer far.Close()
	defer context.AfterFunc(ctx, func() { far.Close() })()
	if _, err := io.WriteString(c, "HTTP/1.1 200 Connection established\r\n\r\n"); err != nil {
		return
	}
	go func() {
		io.Copy(far, in)
		far.Close()
	}()
	io.Copy(c, io.LimitReader(far, mostToRead))
}
