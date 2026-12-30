package transfer

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/md5"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"encoding/base64"
	"encoding/hex"
	"io"
	"maps"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode"
)

// Path-style S3 with Signature Version 4, the standard library only, as SHISO's own (platform/base/backup_storage/s3.py);
// testdata/signing.json holds the two to each other.

const (
	defaultRegion = "us-east-1" // what a storage without regions expects in a signature
	bodyLimit     = 64 << 10
	mostVersion   = 1024 // as long as S3 lets the number of a version be
)

var (
	hostRe    = regexp.MustCompile(`^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$`)
	bucketRe  = regexp.MustCompile(`^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$`)
	plainRe   = regexp.MustCompile(`^[\x21-\x7e]{1,200}$`) // as long as SHISO's record takes
	versionRe = regexp.MustCompile(`^[\x21-\x7e]+$`)       // of at most mostVersion bytes
	errorCode = regexp.MustCompile(`<Code>\s*([A-Za-z0-9]{1,60})\s*</Code>`)
)

// escape is percent encoding as a signature wants it: letters, digits, "-._~" and, in a path, "/" stay.
func escape(s string, keep string) string {
	var b strings.Builder
	for _, c := range []byte(s) {
		if 'a' <= c && c <= 'z' || 'A' <= c && c <= 'Z' || '0' <= c && c <= '9' || strings.IndexByte("-._~"+keep, c) >= 0 {
			b.WriteByte(c)
		} else {
			b.WriteString("%" + strings.ToUpper(hex.EncodeToString([]byte{c})))
		}
	}
	return b.String()
}

func digest(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

func mac(key []byte, text string) []byte {
	m := hmac.New(sha256.New, key)
	m.Write([]byte(text))
	return m.Sum(nil)
}

// signed gives the query as it is sent and every header, signed. path is already encoded.
func signed(method, host, path string, query, headers map[string]string, body []byte, region, keyID, secret string, now time.Time) (string, http.Header) {
	stamp, day := now.Format("20060102T150405Z"), now.Format("20060102")
	every := map[string]string{"host": host, "x-amz-content-sha256": digest(body), "x-amz-date": stamp}
	maps.Copy(every, headers)
	var asked, lines []string
	for _, k := range slices.Sorted(maps.Keys(query)) {
		asked = append(asked, escape(k, "")+"="+escape(query[k], ""))
	}
	names := slices.Sorted(maps.Keys(every))
	for _, k := range names {
		lines = append(lines, k+":"+every[k]+"\n")
	}
	queryText, list := strings.Join(asked, "&"), strings.Join(names, ";")
	request := strings.Join([]string{method, path, queryText, strings.Join(lines, ""), list, every["x-amz-content-sha256"]}, "\n")
	scope := day + "/" + region + "/s3/aws4_request"
	key := []byte("AWS4" + secret)
	for _, part := range []string{day, region, "s3", "aws4_request"} {
		key = mac(key, part)
	}
	signature := hex.EncodeToString(mac(key, "AWS4-HMAC-SHA256\n"+stamp+"\n"+scope+"\n"+digest([]byte(request))))
	out := http.Header{}
	for k, v := range every {
		out.Set(k, v)
	}
	out.Set("Authorization", "AWS4-HMAC-SHA256 Credential="+keyID+"/"+scope+",SignedHeaders="+list+",Signature="+signature)
	return queryText, out
}

// client talks to one bucket of one storage, at the one address that was checked.
type client struct {
	host, address  string // as the signature and TLS say it, and where it is connected
	region, bucket string
	folder         string // "" or without "/" at either end
	keyID, secret  string
	link           *http.Client
}

// endpoint reads "https://name" or "https://name:port", nothing else.
func endpoint(text string) (host string, port int, ok bool) {
	u, err := url.Parse(text)
	if err != nil || u.Scheme != "https" || u.User != nil || u.Opaque != "" || strings.Trim(u.Path, "/") != "" ||
		strings.ContainsAny(text, "?#@ ") {
		return "", 0, false
	}
	host, port = u.Hostname(), 443
	if p := u.Port(); p != "" {
		if port, err = strconv.Atoi(p); err != nil || port < 1 || port > 65535 {
			return "", 0, false
		}
	}
	if !hostRe.MatchString(host) {
		return "", 0, false
	}
	last := host[strings.LastIndexByte(host, '.')+1:]
	if last == "" || !unicode.IsLetter(rune(last[0])) { // not 127.1, 2130706433 or 0x7f000001
		if a, err := netip.ParseAddr(host); err != nil || !a.Is4() {
			return "", 0, false
		}
	}
	return host, port, true
}

func (j Job) client(ctx context.Context, p place, keyID, secret string) (*client, error) {
	name, port, ok := endpoint(p.Endpoint)
	folder := strings.Trim(p.Folder, "/")
	parts := strings.Split(folder, "/")
	clean := folder == "" || !slices.ContainsFunc(parts, func(s string) bool {
		return s == "" || s == "." || s == ".." || strings.ContainsFunc(s, func(r rune) bool { return !unicode.IsPrint(r) })
	})
	if !ok || !clean || !bucketRe.MatchString(p.Bucket) || p.Region != "" && !plainRe.MatchString(p.Region) || !plainRe.MatchString(keyID) || secret == "" {
		return nil, &failure{word: badRequest}
	}
	address, err := j.checked(ctx, name, p.AllowPrivate)
	if err != nil {
		return nil, err
	}
	c := &client{host: name, address: netip.AddrPortFrom(address, uint16(port)).String(), region: p.Region, bucket: p.Bucket, folder: folder, keyID: keyID, secret: secret}
	if port != 443 {
		c.host += ":" + strconv.Itoa(port)
	}
	if c.region == "" {
		c.region = defaultRegion
	}
	c.link = &http.Client{
		// A redirect could lead anywhere: it is an answer like any other, and a failure.
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		Transport: &http.Transport{ // no proxy of the environment, and no connection anywhere else
			DialContext:        func(ctx context.Context, _, _ string) (net.Conn, error) { return j.Dial(ctx, c.address) },
			TLSClientConfig:    &tls.Config{RootCAs: j.Roots, MinVersion: tls.VersionTLS12},
			DisableCompression: true, MaxResponseHeaderBytes: bodyLimit,
		},
	}
	return c, nil
}

type answer struct {
	status int
	header http.Header
	body   []byte
}

// failed is what the storage answered, in fixed words.
func (a answer) failed() error {
	if 300 <= a.status && a.status < 400 {
		return &failure{word: redirect}
	}
	code := "http_" + strconv.Itoa(a.status)
	if m := errorCode.FindSubmatch(a.body); m != nil && codes[string(m[1])] != "" {
		code = codes[string(m[1])]
	}
	return &failure{word: storageSaid, code: code}
}

func (c *client) ask(ctx context.Context, method, key, version string, headers map[string]string, body []byte) (answer, error) {
	path := "/" + escape(c.bucket+"/"+key, "/")
	query := map[string]string{}
	if version != "" {
		query["versionId"] = version
	}
	asked, every := signed(method, c.host, path, query, headers, body, c.region, c.keyID, c.secret, time.Now().UTC())
	target := "https://" + c.host + path
	if asked != "" {
		target += "?" + asked
	}
	req, err := http.NewRequestWithContext(ctx, method, target, bytes.NewReader(body))
	if err != nil {
		return answer{}, &failure{word: badRequest}
	}
	req.URL.RawPath = path // what was signed, letter for letter
	req.Header = every
	res, err := c.link.Do(req)
	if err != nil {
		return answer{}, &failure{word: unreachable} // the error's text can hold the address
	}
	defer res.Body.Close()
	text, err := io.ReadAll(io.LimitReader(res.Body, bodyLimit+1))
	switch {
	case err != nil:
		return answer{}, &failure{word: unreachable}
	case len(text) > bodyLimit:
		return answer{}, &failure{word: answerTooLong}
	}
	return answer{res.StatusCode, res.Header, text}, nil
}

// version is the storage's number of an object, "" where it keeps none. A number that cannot be used is a failure: a
// delete without it would only hide the file.
func (c *client) version(a answer) (string, error) {
	v := a.header.Get("x-amz-version-id")
	if v == "" || v == "null" {
		return "", nil
	}
	if len(v) > mostVersion || !versionRe.MatchString(v) || strings.Contains(v, c.keyID) || strings.Contains(v, c.secret) {
		return "", &failure{word: notRemoved}
	}
	return v, nil
}

// tryOut writes a file, reads it back and removes it. It answers the day until which the bucket's lock keeps the file,
// "" when it is gone.
func (c *client) tryOut(ctx context.Context) (until string, err error) {
	key, data := strings.TrimPrefix(c.folder+"/"+name(), "/"), []byte(rand.Text())
	sum := md5.Sum(data) // a bucket with a lock takes no file without it
	put, err := c.ask(ctx, "PUT", key, "", map[string]string{"content-md5": base64.StdEncoding.EncodeToString(sum[:])}, data)
	if err == nil && put.status != http.StatusOK {
		err = put.failed()
	}
	version := ""
	if err == nil {
		version, err = c.version(put)
	}
	removed := false
	defer func() { // the file can have arrived although the answer did not; the first reason is the one to show
		if !removed {
			late, cancel := context.WithTimeout(context.WithoutCancel(ctx), 20*time.Second) // also when the time is up
			defer cancel()
			c.remove(late, key, version)
		}
	}()
	if err != nil {
		return "", err
	}
	found, err := c.ask(ctx, "GET", key, "", nil, nil)
	switch {
	case err != nil:
		return "", err
	case found.status != http.StatusOK:
		return "", found.failed()
	case !bytes.Equal(found.body, data):
		return "", &failure{word: otherContent}
	}
	if version == "" {
		if version, err = c.version(found); err != nil {
			return "", err
		}
	}
	removed = true
	return c.remove(ctx, key, version)
}

// remove deletes the object, its version where the storage keeps them: a delete without one only marks it.
func (c *client) remove(ctx context.Context, key, version string) (string, error) {
	if version == "" {
		if head, err := c.ask(ctx, "HEAD", key, "", nil, nil); err == nil && head.status == http.StatusOK {
			if version, err = c.version(head); err != nil {
				return "", err
			}
		}
	}
	gone, err := c.ask(ctx, "DELETE", key, version, nil, nil)
	if err != nil {
		return "", err
	}
	after, err := c.ask(ctx, "HEAD", key, version, nil, nil)
	if err != nil {
		return "", err
	}
	if after.status == http.StatusNotFound {
		return "", nil
	}
	if version != "" && gone.status == http.StatusForbidden {
		kept, err := time.Parse(time.RFC3339, after.header.Get("x-amz-object-lock-retain-until-date"))
		if err == nil {
			return kept.UTC().Format("2006-01-02"), nil
		}
	}
	if gone.status >= 300 {
		return "", gone.failed()
	}
	return "", &failure{word: notRemoved}
}
