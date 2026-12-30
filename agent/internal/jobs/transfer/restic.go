package transfer

import (
	"cmp"
	"context"
	"crypto/rand"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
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
	server := &http.Server{ReadHeaderTimeout: 10 * time.Second, MaxHeaderBytes: 8 << 10, ErrorLog: log.New(io.Discard, "", 0),
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method != http.MethodConnect || r.Host != wanted {
				w.WriteHeader(http.StatusForbidden)
				return
			}
			j.pass(ctx, w, address)
		})}
	go server.Serve(ln)
	return ln.Addr().String(), func() { cancel(); server.Close() }, nil
}

func (j Job) pass(ctx context.Context, w http.ResponseWriter, address string) {
	far, err := j.Dial(ctx, address)
	if err != nil {
		w.WriteHeader(http.StatusBadGateway)
		return
	}
	defer far.Close()
	c, buffered, err := http.NewResponseController(w).Hijack()
	if err != nil {
		return
	}
	defer c.Close()
	// A taken-over connection is no longer the server's to close.
	defer context.AfterFunc(ctx, func() { c.Close(); far.Close() })()
	if _, err := io.WriteString(c, "HTTP/1.1 200 Connection established\r\n\r\n"); err != nil {
		return
	}
	go func() {
		io.Copy(far, buffered)
		far.Close()
	}()
	io.Copy(c, io.LimitReader(far, cmp.Or(j.most, mostToRead)))
}
