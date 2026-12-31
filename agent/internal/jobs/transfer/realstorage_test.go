package transfer

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"io"
	"math/big"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// The same calls with the real restic and a real storage server that knows versions and locks: the CI job `storage`.
// Elsewhere this is skipped; where SHISO_NEEDS_STORAGE is set, anything that is missing fails it.
//
// The server speaks plain HTTP on this machine, and neither the job nor restic may connect to this machine. So the test
// gives the storage a name, puts TLS in front of it and lets the job's dial lead there from a private address.

const realName = "storage.test"

// tlsFront takes TLS off and passes on to address.
func tlsFront(t *testing.T, address string) (front string, certificate []byte) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	template := &x509.Certificate{SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: realName}, DNSNames: []string{realName},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour), IsCA: true, BasicConstraintsValid: true,
		KeyUsage: x509.KeyUsageDigitalSignature | x509.KeyUsageCertSign, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	ln, err := tls.Listen("tcp", "127.0.0.1:0", &tls.Config{Certificates: []tls.Certificate{{Certificate: [][]byte{der}, PrivateKey: key}}, MinVersion: tls.VersionTLS12})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				defer c.Close()
				far, err := net.Dial("tcp", address)
				if err != nil {
					return
				}
				defer far.Close()
				go io.Copy(far, c)
				io.Copy(c, far)
			}()
		}
	}()
	return ln.Addr().String(), pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})
}

func TestRealStorage(t *testing.T) {
	address, login, restic := os.Getenv("SHISO_TEST_STORAGE_ADDRESS"), os.Getenv("SHISO_TEST_STORAGE_LOGIN"), os.Getenv("SHISO_TEST_RESTIC")
	if address == "" || login == "" || restic == "" {
		if os.Getenv("SHISO_NEEDS_STORAGE") != "" {
			t.Fatal("restic and a storage server are needed here")
		}
		t.Skip("restic and a storage server are not here")
	}
	keyID, secret, _ := strings.Cut(login, ":")
	front, certificate := tlsFront(t, address)
	trust := filepath.Join(t.TempDir(), "storage.pem")
	if err := os.WriteFile(trust, certificate, 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("SSL_CERT_FILE", trust) // for restic
	roots := x509.NewCertPool()
	roots.AppendCertsFromPEM(certificate)
	var connections atomic.Int32
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Minute)
	defer cancel()

	for _, bucket := range []string{"plain", "compliance"} {
		t.Run(bucket, func(t *testing.T) {
			out := &bytes.Buffer{}
			job := New(7, t.TempDir(), nil, func(...string) (map[string]string, error) {
				return map[string]string{keyIDName: keyID, secretName: secret,
					placeName: `{"endpoint":"https://` + realName + `","region":"","bucket":"` + bucket + `","folder":"odoo","allow_private":true}`}, nil
			}, out)
			job.Restic, job.Roots = restic, roots
			job.Lookup = func(context.Context, string) ([]netip.Addr, error) {
				return []netip.Addr{netip.MustParseAddr("10.255.0.1")}, nil
			}
			job.Dial = func(ctx context.Context, _ string) (net.Conn, error) {
				connections.Add(1)
				return (&net.Dialer{}).DialContext(ctx, "tcp", front)
			}
			q := Request{ID: requestID, Environment: 7, Kind: s3Kind}
			if err := os.WriteFile(filepath.Join(job.Requests, RequestFile), []byte(q.Text()), 0o644); err != nil {
				t.Fatal(err)
			}

			// the test of the destination, as the job does it
			job.Run(ctx)
			lines := strings.Split(strings.TrimSpace(out.String()), "\n")
			last, ok := ParseLine(lines[len(lines)-1])
			if !ok || last.Event != "tested" || (last.Until != "") != (bucket == "compliance") {
				t.Fatalf("%s", out)
			}

			// restic makes a store, backs up one file and reads it back, all through the forwarder
			c, err := job.client(ctx, place{Endpoint: "https://" + realName, Bucket: bucket, Folder: "odoo", AllowPrivate: true}, keyID, secret)
			if err != nil {
				t.Fatal(err)
			}
			way, stop, err := job.forward(ctx, c.hostPort(), c.address)
			if err != nil {
				t.Fatal(err)
			}
			defer stop()
			store := "odoo/" + name()
			file := filepath.Join(t.TempDir(), "dump")
			content := []byte(rand.Text())
			if err := os.WriteFile(file, content, 0o600); err != nil {
				t.Fatal(err)
			}
			run := func(args ...string) []byte {
				cmd := exec.CommandContext(ctx, restic, append([]string{"-r", "s3:https://" + realName + "/" + bucket + "/" + store,
					"-o", "s3.bucket-lookup=path", "--no-cache"}, args...)...)
				cmd.Env = c.environment(way, "a password of this test")
				var said bytes.Buffer
				cmd.Stderr = &said
				found, err := cmd.Output()
				if err != nil {
					t.Fatalf("restic %s: %v\n%s", args[0], err, said.String())
				}
				return found
			}
			before := connections.Load()
			run("init")
			run("backup", file)
			if found := run("dump", "latest", file); !bytes.Equal(found, content) {
				t.Fatalf("read back %q", found)
			}
			run("check")
			if connections.Load() == before {
				t.Fatal("restic did not go through the forwarder")
			}

			// a locked file cannot be deleted: not its version, which is all that would free it
			if bucket != "compliance" {
				return
			}
			head, err := c.ask(ctx, "HEAD", store+"/config", "", nil, nil)
			version, bad := c.version(head)
			if err != nil || bad != nil || head.status != 200 || version == "" {
				t.Fatal(err, head.status, version)
			}
			gone, err := c.ask(ctx, "DELETE", store+"/config", version, nil, nil)
			if err != nil || gone.status != 403 {
				t.Fatal("a locked version was deleted", err, gone.status)
			}
			if still, err := c.ask(ctx, "HEAD", store+"/config", version, nil, nil); err != nil || still.status != 200 {
				t.Fatal("the locked version is gone", err, still.status)
			}
			run("snapshots")
		})
	}
}
