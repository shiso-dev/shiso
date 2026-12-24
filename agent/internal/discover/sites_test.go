package discover

import (
	"context"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
)

// nginxMain is what Debian and Ubuntu install as nginx.conf, shortened.
const nginxMain = `user www-data;
include /etc/nginx/modules-enabled/*.conf;
events { worker_connections 768; }
http {
    include /etc/nginx/mime.types;
    include /etc/nginx/conf.d/*.conf;
    include /etc/nginx/sites-enabled/*;
}
`

// nginxHost has the usual nginx.conf and these files; "x" is short for sites-enabled/x.
func nginxHost(files map[string]string) *fakeHost {
	h := newHost()
	h.files["/etc/nginx/nginx.conf"] = nginxMain
	h.files["/etc/nginx/mime.types"] = "types { text/html html; }"
	for name, text := range files {
		if !strings.HasPrefix(name, "/") {
			name = "/etc/nginx/sites-enabled/" + name
		}
		h.files[name] = text
	}
	return h
}

// blocks are the routes of one site name, in the order the agent sends them.
func blocks(t *testing.T, out M, name string) []M {
	t.Helper()
	var found []M
	for _, r := range items(t, out, "routes") {
		for _, n := range r["server_names"].([]any) {
			if n == name {
				found = append(found, r)
			}
		}
	}
	if len(found) == 0 {
		t.Fatalf("no route named %q in %v", name, items(t, out, "routes"))
	}
	return found
}

func list(m M, key string) string {
	if m[key] == nil {
		return "absent"
	}
	return "[" + csv(m[key]) + "]"
}

// unread is what the agent says about the configuration of one proxy: an entry without a name.
func unread(t *testing.T, out M, kind string) string {
	t.Helper()
	for _, r := range items(t, out, "routes") {
		if r["kind"] == kind && r["unread"] != nil {
			same(t, "the entry has no site", csv(r["server_names"])+csv(r["proxy_pass"]), "")
			return list(r, "unread")
		}
	}
	return "absent"
}

// sites are the routes that stand for a site.
func sites(t *testing.T, out M) []M {
	return slices.DeleteFunc(items(t, out, "routes"), func(r M) bool { return r["unread"] != nil })
}

// The two servers of Odoo's own deployment page: named upstreams for the two ports, and a rewrite
// that sends http to https.
func TestTheNginxExampleOfOdoosDocumentation(t *testing.T) {
	out := run(t, Edge, nginxHost(map[string]string{"odoo.conf": `
upstream odoo { server 127.0.0.1:8069; }
upstream odoochat { server 127.0.0.1:8072; }
map $http_upgrade $connection_upgrade { default upgrade; '' close; }
server {
  listen 80;
  server_name odoo.example.test;
  rewrite ^(.*) https://$host$1 permanent;
}
server {
  listen 443 ssl;
  server_name odoo.example.test;
  proxy_read_timeout 720s;
  ssl_certificate /etc/ssl/nginx/server.crt;
  ssl_certificate_key /etc/ssl/nginx/server.key;
  location /websocket { proxy_pass http://odoochat; proxy_set_header X-Real-IP $remote_addr; }
  location / { proxy_redirect off; proxy_pass http://odoo; }
}`}).env())
	b := blocks(t, out, "odoo.example.test")
	same(t, "two blocks", len(b), 2)
	same(t, "the http block goes back to the same name", list(b[0], "redirects"), "[$host]")
	same(t, "the http block leads nowhere else", list(b[0], "upstreams"), "absent")
	same(t, "names become addresses", list(b[1], "upstreams"), "[127.0.0.1:8072,127.0.0.1:8069]")
	same(t, "a block that serves is no redirect", list(b[1], "redirects"), "absent")
	same(t, "what was sent before stays", csv(b[1]["proxy_pass"]), "http://odoochat,http://odoo")
	same(t, "everything was read", unread(t, out, "nginx"), "[]")
	same(t, "status", sub(t, out, "probes", "nginx")["status"], StatusOK)
}

func TestWhereAnNginxSiteLeads(t *testing.T) {
	site := func(pass string) string { return "server { server_name a.test; location / { " + pass + "; } }" }
	var many []string
	for i := 0; i < 20; i++ {
		many = append(many, fmt.Sprintf("server 127.0.0.1:%d;", 9000+i))
	}
	for name, c := range map[string]struct {
		files map[string]string
		want  string
	}{
		"upstream in another file, other letter case": {map[string]string{"a": site("proxy_pass http://ODOO/x"), "/etc/nginx/conf.d/z.conf": "upstream odoo { server 127.0.0.1:8069 max_fails=0; }"}, "[127.0.0.1:8069]"},
		"upstream in nginx.conf itself":               {map[string]string{"a": site("proxy_pass http://odoo"), "/etc/nginx/nginx.conf": strings.Replace(nginxMain, "http {", "http { upstream odoo { server localhost:8069; }", 1)}, "[localhost:8069]"},
		"every server counts, also a spare one":       {map[string]string{"a": site("proxy_pass http://o") + "upstream o { server 127.0.0.1:8069; server 10.0.0.5:8069 backup; server 10.0.0.6:8069 down; }"}, "[127.0.0.1:8069,10.0.0.5:8069,10.0.0.6:8069]"},
		"one name in two files":                       {map[string]string{"a": site("proxy_pass http://o") + "upstream o { server 127.0.0.1:8069; }", "b": "upstream o { server 10.0.0.5:8069; }"}, "[127.0.0.1:8069,10.0.0.5:8069]"},
		"an upstream named like an address":           {map[string]string{"a": site("proxy_pass http://127.0.0.1") + "upstream 127.0.0.1 { server 10.0.0.5:8069; }"}, "[10.0.0.5:8069]"},
		"a name nobody defines":                       {map[string]string{"a": site("proxy_pass http://odoo")}, "[odoo]"},
		"a variable":                                  {map[string]string{"a": site("proxy_pass http://$b") + "upstream b { server 127.0.0.1:8069; }"}, "[$b]"},
		"a variable after the port":                   {map[string]string{"a": site("proxy_pass http://127.0.0.1:8069$x")}, "[127.0.0.1:8069$x]"},
		"a socket":                                    {map[string]string{"a": site("proxy_pass http://unix:/run/odoo.sock")}, "[unix:]"},
		"PHP beside Odoo":                             {map[string]string{"a": site("proxy_pass http://127.0.0.1:8069; location /p { fastcgi_pass 127.0.0.1:9000; }")}, "[127.0.0.1:8069,127.0.0.1:9000]"},
		"an upstream with an include nobody read":     {map[string]string{"a": site("proxy_pass http://o") + "upstream o { server 127.0.0.1:8069; include /srv/o; }"}, "[127.0.0.1:8069,unknown]"},
		"a snippet that was read":                     {map[string]string{"a": site("include snippets/odoo.conf"), "/etc/nginx/snippets/odoo.conf": "proxy_pass http://127.0.0.1:8069;"}, "[127.0.0.1:8069]"},
		"more servers than are sent":                  {map[string]string{"a": site("proxy_pass http://o") + "upstream o { " + strings.Join(many, "") + " }"}, "last more"},
		"a user name in the address":                  {map[string]string{"a": site("proxy_pass http://u:" + secret + "@127.0.0.1:8069")}, "[unknown]"},
	} {
		b := blocks(t, run(t, Edge, nginxHost(c.files).env()), "a.test")[0]
		got := list(b, "upstreams")
		if all, _ := b["upstreams"].([]any); c.want == "last more" && len(all) == 16 && all[15] == "more" {
			continue
		}
		same(t, name, got, c.want)
	}
}

// A block is known to do nothing but answer only when each of its directives is on a list.
func TestNginxBlocksThatOnlyAnswer(t *testing.T) {
	for conf, want := range map[string]string{
		"return 301 https://acme.test$request_uri;":                                              "[acme.test]",
		"return https://acme.test;":                                                              "[acme.test]",
		"return 301 https://ACME.test./x;":                                                       "[ACME.test.]",
		"return 301 https://acme.test:443/;":                                                     "[acme.test]",
		"return 301 http://acme.test:80;":                                                        "[acme.test]",
		"return 301 https://acme.test:8443/;":                                                    "[acme.test:8443]",
		"return 301 $scheme://acme.test$request_uri;":                                            "[acme.test]",
		"return 301 https://$host$request_uri;":                                                  "[$host]",
		"return 301 https://$server_name$request_uri;":                                           "[www.test]",
		"rewrite ^ https://acme.test$request_uri? permanent;":                                    "[acme.test]",
		"rewrite ^/(.*)$ https://acme.test/$1 permanent;":                                        "[acme.test]",
		"location / { return 301 https://acme.test$request_uri; }":                               "[acme.test]",
		"if ($host = www.test) { return 301 https://$host$request_uri; } listen 80; return 404;": "[$host]",
		"return 444;":                       "[]",
		"location / { return 403 \"no\"; }": "[]",
		"listen 443 ssl; ssl_certificate /c; ssl_protocols TLSv1.3; access_log off; return 301 https://acme.test$request_uri;":                                           "[acme.test]",
		"include /etc/letsencrypt/options-ssl-nginx.conf; return 301 https://acme.test;":                                                                                 "[acme.test]",
		"location ^~ /.well-known/acme-challenge/ { root /srv; default_type text/plain; try_files $uri =404; } location / { return 301 https://acme.test$request_uri; }": "[acme.test]",
		"location /.well-known/acme-challenge/ { alias /srv/; } return 301 https://$host$request_uri;":                                                                   "[$host]",
		"if ($scheme = http) { return 301 https://$host$request_uri; } return 444;":                                                                                      "[$host]",
		// anything else serves something, or may
		"location /.well-known/acme-challenge/ { proxy_pass http://127.0.0.1:9000; } location / { return 301 https://acme.test; }":      "absent",
		"location /.well-known/acme-challenge/ { root /srv; location /x { return 404; } } location / { return 301 https://acme.test; }": "absent",
		"location /.well-known/acme-challenge { root /srv; } location / { return 301 https://acme.test; }":                              "absent",
		"location ~ /.well-known/acme-challenge/ { root /srv; } location / { return 301 https://acme.test; }":                           "absent",
		"location /.well-known/ { root /srv; } location / { return 301 https://acme.test; }":                                            "absent",
		"location /.well-known/acme-challenge/ { root /srv; }":                                                                          "absent",
		"rewrite ^/(.*)$ https://acme.test$1 permanent;":                                                                                "absent",
		"return 301 https://$http_host$request_uri;":                                                                                    "absent",
		"return 301 https://acme.test$x/;":                                                                                              "absent",
		"return 301 https://acme.test@other.test/;":                                                                                     "absent",
		"return 301 https://$target;":                                                                                                   "absent",
		"return 301 /web;":                                                                                                              "absent",
		"return 200 ok;":                                                                                                                "absent",
		"return 503;":                                                                                                                   "absent",
		"if ($host = b.test) { return 301 https://acme.test; }":                                                                         "absent",
		"location /old { return 301 https://acme.test; }":                                                                               "absent",
		"location = / { return 301 https://acme.test; }":                                                                                "absent",
		"rewrite ^/old https://acme.test permanent;":                                                                                    "absent",
		"rewrite ^(.*) /index.html last;":                                                                                               "absent",
		"root /var/www; return 301 https://acme.test;":                                                                                  "absent",
		"include /srv/x; return 301 https://acme.test;":                                                                                 "absent",
		"include snippets/serve.conf; return 301 https://acme.test;":                                                                    "absent",
		"error_page 404 = @o; return 404;":                                                                                              "absent",
		"return 301 https://acme.test; location /x { proxy_pass http://127.0.0.1:9000; }":                                               "absent",
		"location / { return 301 https://acme.test; } location /x { fastcgi_pass 10.0.0.5:9; }":                                         "absent",
		"location / { return 301 https://acme.test; } location /x { alias /srv; }":                                                      "absent",
		"location / { if ($a) { return 301 https://acme.test; } }":                                                                      "absent",
		"return 301 https://acme.test; content_by_lua_block { ngx.say('x') }":                                                           "absent",
		"listen 80;": "absent",
	} {
		h := nginxHost(map[string]string{
			"a": "server { server_name www.test www2.test; " + conf + " }",
			"/etc/letsencrypt/options-ssl-nginx.conf": "ssl_session_cache shared:le_nginx_SSL:10m;\nssl_protocols TLSv1.2 TLSv1.3;\n",
			"/etc/nginx/snippets/serve.conf":          "location /x { proxy_pass http://10.0.0.5:8069; }",
		})
		same(t, conf, list(blocks(t, run(t, Edge, h.env()), "www.test")[0], "redirects"), want)
	}
}

func TestAnErrorPageForAllSitesMakesNoAnswerCertain(t *testing.T) {
	h := nginxHost(map[string]string{"a": "server { server_name a.test; return 404; }", "/etc/nginx/conf.d/e.conf": "error_page 404 /x;"})
	same(t, "it may lead elsewhere", list(blocks(t, run(t, Edge, h.env()), "a.test")[0], "redirects"), "absent")
}

func TestNamesInAnIncludedFileAreNamesOfTheSite(t *testing.T) {
	h := nginxHost(map[string]string{"a": "server { server_name a.test; include snippets/n.conf; return 444; }", "/etc/nginx/snippets/n.conf": "server_name b.test;"})
	same(t, "b.test", len(blocks(t, run(t, Edge, h.env()), "b.test")), 1)
}

func TestAnNginxBlockWithoutANameIsSent(t *testing.T) {
	out := run(t, Edge, nginxHost(map[string]string{
		"a": "server { listen 80 default_server; location / { proxy_pass http://10.0.0.9:8069; } }",
		"b": "server { listen 81; server_name _; return 444; }",
	}).env())
	b := blocks(t, out, "_")
	if len(b) != 2 {
		t.Fatalf("both are sent, not %v", b)
	}
	same(t, "where it leads", list(b[0], "upstreams"), "[10.0.0.9:8069]")
	same(t, "the other refuses", list(b[1], "redirects"), "[]")
}

// Whatever was not read is named, so that nobody takes a part for the whole.
func TestWhatIsNotReadOfNginxIsNamed(t *testing.T) {
	lots := map[string]string{}
	for i := 0; i < maxFiles+1; i++ {
		lots[fmt.Sprintf("s%03d", i)] = "# empty"
	}
	odoo := "server { server_name a.test; location / { proxy_pass http://127.0.0.1:8069; } }"
	for name, c := range map[string]struct {
		files map[string]string
		want  string
	}{
		"nothing":                  {map[string]string{"a": odoo}, "[]"},
		"a refused include":        {map[string]string{"a": strings.Replace(odoo, "location", "include /srv/x.conf; location", 1)}, "[/srv/x.conf]"},
		"an include in a location": {map[string]string{"a": "server { server_name a.test; location / { include /srv/*.conf; } }"}, "[/srv/*.conf]"},
		"an include in an include": {map[string]string{"a": "include snippets/one.conf;" + odoo, "/etc/nginx/snippets/one.conf": "include /srv/two;"}, "[/srv/two]"},
		"another folder of sites":  {map[string]string{"a": odoo, "/etc/nginx/nginx.conf": strings.Replace(nginxMain, "http {", "http { include /srv/sites/*;", 1)}, "[/srv/sites/*]"},
		"TCP forwarding":           {map[string]string{"a": odoo, "/etc/nginx/nginx.conf": nginxMain + "stream { server { listen 443; proxy_pass 10.0.0.5:443; } }"}, "[stream in /etc/nginx/nginx.conf]"},
		"TCP forwarding in a part": {map[string]string{"a": odoo, "/etc/nginx/modules-enabled/s.conf": "stream { server { listen 443; } }"}, "[stream in /etc/nginx/modules-enabled/s.conf]"},
		"more files than are read": {lots, "[more than 64 files in /etc/nginx/sites-enabled]"},
		"a script in Lua":          {map[string]string{"a": "server { server_name a.test; content_by_lua_block { -- don't } } }"}, "[a part of /etc/nginx/sites-enabled/a,a script in /etc/nginx/sites-enabled/a]"},
		"an unbalanced file":       {map[string]string{"a": odoo + "}" + odoo}, "[a part of /etc/nginx/sites-enabled/a]"},
		"more names than are sent": {map[string]string{"a": "server { server_name " + strings.Repeat("a.test ", 17) + "; return 444; }"}, "[more than 16 names in /etc/nginx/sites-enabled/a]"},
		"an include of itself":     {map[string]string{"a": odoo, "/etc/nginx/snippets/l.conf": "include snippets/l.conf;", "b": "include snippets/l.conf;"}, "[/etc/nginx/snippets/l.conf]"},
	} {
		same(t, name, unread(t, run(t, Edge, nginxHost(c.files).env()), "nginx"), c.want)
	}
	h := nginxHost(map[string]string{"a": odoo})
	delete(h.files, "/etc/nginx/nginx.conf")
	same(t, "no nginx.conf where it should be", unread(t, run(t, Edge, h.env()), "nginx"), "[/etc/nginx/nginx.conf]")
	h.allow = []string{"/etc/nginx/sites-enabled/*", "/etc/nginx/conf.d/*.conf"} // an older helper.toml
	out := run(t, Edge, h.env())
	same(t, "an older helper.toml", unread(t, out, "nginx"), "[/etc/nginx/nginx.conf]")
	same(t, "it does not make the scan partial", sub(t, out, "probes", "nginx")["status"], StatusOK)
}

// The operator may have added the very pattern that Nginx includes; its folder has no fixed name.
func TestAnIncludeOverSeveralFoldersIsNamed(t *testing.T) {
	for _, pattern := range []string{"/etc/nginx/vhosts/*/*.conf", "/etc/nginx/vhosts/b/[!a]*.conf"} {
		h := nginxHost(map[string]string{"/etc/nginx/nginx.conf": "http { include " + pattern + "; }", "/etc/nginx/vhosts/b/x.conf": "server { server_name b.test; location / { proxy_pass http://10.0.0.9; } }"})
		h.allow = append(h.allow, pattern)
		same(t, pattern, unread(t, run(t, Edge, h.env()), "nginx"), "["+pattern+"]")
	}
}

func TestAPortInOneWordIsAnOptionWithoutItsValue(t *testing.T) {
	d := describeArgv([]string{"odoo", "-p8070", "-psecret"})
	same(t, "names", csv(d["option_names"]), "p")
}

func TestASiteInNginxConfItselfIsFoundOnceAndTheOthersStayAsTheyWere(t *testing.T) {
	out := run(t, Edge, nginxHost(map[string]string{
		"a":                            "server { server_name a.test; include snippets/tls.conf; location / { proxy_pass http://127.0.0.1:8069; } }",
		"/etc/nginx/nginx.conf":        strings.Replace(nginxMain, "http {", "http { server { server_name main.test; root /srv; }", 1),
		"/etc/nginx/snippets/tls.conf": "ssl_certificate /etc/ssl/other.pem;",
	}).env())
	same(t, "two sites", len(sites(t, out)), 2)
	same(t, "its file", blocks(t, out, "main.test")[0]["file"], "/etc/nginx/nginx.conf")
	a := blocks(t, out, "a.test")[0]
	same(t, "the file of the other", a["file"], "/etc/nginx/sites-enabled/a")
	same(t, "a certificate named in a snippet is not new", list(a, "ssl_certificate"), "[]")
}

func TestCaddySites(t *testing.T) {
	for conf, want := range map[string]string{ // upstreams, redirects, unread
		"a.test {\n reverse_proxy localhost:8069\n}": "[localhost:8069] absent []",
		"a.test {\n reverse_proxy :8069\n}":          "[127.0.0.1:8069] absent []",
		"a.test {\n reverse_proxy /ws* 127.0.0.1:8072\n reverse_proxy 127.0.0.1:8069 {\n  to 10.0.0.5:8069\n }\n}": "[127.0.0.1:8072,127.0.0.1:8069,10.0.0.5:8069] absent []",
		"a.test {\n reverse_proxy localhost:8069 {$OTHER}\n}":                                                      "[localhost:8069,unknown] absent []",
		"a.test {\n reverse_proxy localhost:8069 {\n  dynamic a other.test 80\n }\n}":                              "[localhost:8069,unknown] absent []",
		"a.test {\n php_fastcgi 127.0.0.1:9000\n}":                                                                 "[127.0.0.1:9000,unknown] absent []", // no Odoo
		"(o) {\n reverse_proxy 10.0.0.5:8069\n}\na.test {\n import o\n reverse_proxy localhost:8069\n}":            "[10.0.0.5:8069,localhost:8069] absent []",
		"(o) {\n encode gzip\n log\n}\na.test {\n import o\n redir https://acme.test{uri} permanent\n}":            "absent [acme.test] []",
		"a.test {\n redir https://acme.test{uri}\n tls {\n  protocols tls1.3\n }\n}":                               "absent [acme.test] []",
		"a.test {\n redir * https://{host}{uri} 301\n}":                                                            "absent [$host] []",
		"a.test {\n respond 404\n}":                                              "absent [] []",
		"a.test {\n respond \"not here\" 403 {\n  close\n }\n}":                  "absent [] []",
		"a.test {\n abort\n}":                                                    "absent [] []",
		"a.test {\n respond \"hi\"\n}":                                           "absent absent []",
		"a.test {\n respond /x 404\n}":                                           "absent absent []",
		"a.test {\n redir @m https://acme.test\n}":                               "absent absent []",
		"a.test {\n redir /old https://acme.test\n}":                             "absent absent []",
		"a.test {\n redir https://acme.test{x}\n}":                               "absent absent []",
		"a.test {\n redir https://acme.test\n file_server\n}":                    "absent absent []",
		"a.test {\n redir https://acme.test\n handle /x {\n  root * /srv\n }\n}": "absent absent []",
		"a.test {\n import more/*.caddy\n redir https://acme.test\n}":            "absent absent [import more/*.caddy]",
		"a.test {\n handle /.well-known/acme-challenge/* {\n  root * /srv\n  file_server\n }\n handle {\n  redir https://acme.test{uri}\n }\n}": "absent [acme.test] []",
		"a.test {\n handle /.well-known/acme-challenge/* {\n  reverse_proxy :9000\n }\n handle {\n  redir https://acme.test{uri}\n }\n}":        "[127.0.0.1:9000] absent []",
		"a.test {\n handle /.well-known/* {\n  file_server\n }\n handle {\n  redir https://acme.test{uri}\n }\n}":                               "absent absent []",
		"a.test {\n handle /.well-known/acme-challenge/* {\n  file_server\n }\n}":                                                               "absent absent []",
		"a.test {\n redir https://acme.test html\n}":                                                                                            "absent absent []",
		"a.test {\n import more/*.caddy " + secret + "\n abort\n}":                                                                              "absent absent [import more/*.caddy]",
		"a.test {\n abort\n}\n{$SITES} {\n abort\n}":                                                                                            "absent [] [{$SITES}]",
		"{\n layer4 {\n  :443 {\n  }\n }\n}\na.test {\n abort\n}":                                                                               "absent [] [layer4]",
		"a.test {\n respond <<X\n  }\n  X 200\n}":                                                                                               "absent absent [a line outside a site,a part of /etc/caddy/Caddyfile]",
		"import sites/*\na.test {\n abort\n}":                                                                                                   "absent [] [import sites/*]",
		"b.test,\na.test {\n abort\n}":                                                                                                          "absent [] [a line outside a site]",
	} {
		h := newHost()
		h.files["/etc/caddy/Caddyfile"] = conf
		out := run(t, Edge, h.env())
		b := blocks(t, out, "a.test")[0]
		same(t, conf, list(b, "upstreams")+" "+list(b, "redirects")+" "+unread(t, out, "caddy"), want)
	}
	h := newHost()
	h.files["/etc/caddy/Caddyfile"] = "a.test\nreverse_proxy localhost:8069\n"
	same(t, "a file without braces", unread(t, run(t, Edge, h.env()), "caddy"), "[a line outside a site]")
}

// traefikHost runs Traefik with these arguments and mounts beside one container with these labels.
func traefikHost(args []string, mounts []map[string]any, labels map[string]string) *fakeHost {
	h := newHost()
	h.setContainers([]fakeContainer{
		{"a1b2c3d4e5f6", "edge", "traefik", "traefik:v3.5", nil, nil, mounts, args},
		{"b1b2c3d4e5f6", "shop", "odoo", "odoo:18.0", nil, labels, nil, []string{"odoo"}},
	})
	return h
}

var traefikArgs = []string{"--providers.docker=true", "--providers.docker.exposedbydefault=false", "--entrypoints.web.address=:80"}

func TestTraefikRouters(t *testing.T) {
	const r, m = "traefik.http.routers.a.", "traefik.http.middlewares."
	for name, c := range map[string]struct {
		labels map[string]string
		site   string
		want   string // upstreams, redirects
	}{
		"its own container":           {map[string]string{r + "rule": "Host(`a.test`)"}, "a.test", "absent absent"},
		"its own named service":       {map[string]string{r + "rule": "Host(`a.test`)", r + "service": "s@docker", "traefik.http.services.s.loadbalancer.server.port": "8069"}, "a.test", "absent absent"},
		"the service of another":      {map[string]string{r + "rule": "Host(`a.test`)", r + "service": "other@docker"}, "a.test", "[other@docker] absent"},
		"a service with an address":   {map[string]string{r + "rule": "Host(`a.test`)", "traefik.http.services.s.loadbalancer.server.url": "http://10.0.0.5"}, "a.test", "[unknown] absent"},
		"a pattern":                   {map[string]string{r + "rule": "HostRegexp(`.+`)"}, "_", "absent absent"},
		"a name or a pattern":         {map[string]string{r + "rule": "Host(`a.test`) || HostRegexp(`.+`)"}, "_", "absent absent"},
		"no router, only switched on": {map[string]string{"traefik.enable": "true"}, "_", "absent absent"},
		"only a redirect": {map[string]string{r + "rule": "Host(`a.test`)", r + "service": "noop@internal", r + "middlewares": "w@docker",
			m + "w.redirectregex.regex": "^https?://a.test/(.*)", m + "w.redirectregex.replacement": "https://acme.test/${1}"}, "a.test", "[noop@internal] [acme.test]"},
		"only a redirect to https": {map[string]string{r + "rule": "Host(`a.test`)", r + "service": "noop@internal", r + "middlewares": "w",
			m + "w.redirectscheme.scheme": "https"}, "a.test", "[noop@internal] [$host]"},
		"a redirect that lets others through": {map[string]string{r + "rule": "Host(`a.test`)", r + "middlewares": "w",
			m + "w.redirectregex.regex": "x", m + "w.redirectregex.replacement": "https://acme.test/"}, "a.test", "absent absent"},
		"a redirect that only fits a part of the address": {map[string]string{r + "rule": "Host(`a.test`)", r + "service": "noop@internal", r + "middlewares": "w",
			m + "w.redirectregex.regex": "x", m + "w.redirectregex.replacement": "https://acme.test/"}, "a.test", "[noop@internal] absent"},
		"a redirect whose name is a part of the address": {map[string]string{r + "rule": "Host(`a.test`)", r + "service": "noop@internal", r + "middlewares": "w",
			m + "w.redirectregex.regex": "^https?://a.test/(.*)", m + "w.redirectregex.replacement": "https://acme.test${1}"}, "a.test", "[noop@internal] absent"},
		"only Certbot's path":       {map[string]string{r + "rule": "Host(`a.test`) && PathPrefix(`/.well-known/acme-challenge/`)"}, "a.test", "absent []"},
		"Certbot's path of all":     {map[string]string{r + "rule": "PathPrefix(`/.well-known/acme-challenge/`)"}, "_", "absent []"},
		"Certbot's path or another": {map[string]string{r + "rule": "Host(`a.test`) && PathPrefix(`/.well-known/acme-challenge/`, `/x`)"}, "a.test", "absent absent"},
		"everything but a name":     {map[string]string{r + "rule": "!Host(`a.test`)"}, "_", "absent absent"},
		"a name or a path":          {map[string]string{r + "rule": "Host(`a.test`) && (Path(`/x`) || Host(`b.test`)) || Path(`/y`)"}, "_", "absent absent"},
		"a second middleware nobody knows": {map[string]string{r + "rule": "Host(`a.test`)", r + "service": "noop@internal", r + "middlewares": "w,b@file",
			m + "w.redirectscheme.scheme": "https"}, "a.test", "[noop@internal] absent"},
	} {
		b := blocks(t, run(t, Edge, traefikHost(traefikArgs, nil, c.labels).env()), c.site)[0]
		same(t, name, list(b, "upstreams")+" "+list(b, "redirects"), c.want)
	}
}

func TestATraefikSiteWithPathsHasNoOtherName(t *testing.T) {
	h := traefikHost(traefikArgs, nil, map[string]string{"traefik.http.routers.a.rule": "Host(`a.test`) && (Path(`/(x`) || !PathPrefix(`/y`))"})
	same(t, "names", csv(sites(t, run(t, Edge, h.env()))[0]["server_names"]), "a.test")
}

// Traefik spreads the requests of one service name over every container that has it.
func TestATraefikServiceOfTwoContainersIsNotOnesOwn(t *testing.T) {
	h := newHost()
	labels := func(router string) map[string]string {
		return map[string]string{"traefik.http.routers." + router + ".rule": "Host(`" + router + ".test`)", "traefik.http.services.odoo.loadbalancer.server.port": "8069"}
	}
	h.setContainers([]fakeContainer{
		{"b1b2c3d4e5f6", "one", "odoo", "odoo:18.0", nil, labels("a"), nil, nil},
		{"c1b2c3d4e5f6", "two", "odoo", "odoo:18.0", nil, labels("b"), nil, nil},
	})
	same(t, "leads to both", list(blocks(t, run(t, Edge, h.env()), "a.test")[0], "upstreams"), "[odoo@docker]")
}

func TestAnEntryPointThatSendsEverythingToHttpsIsASiteWithoutAName(t *testing.T) {
	h := traefikHost(append([]string{"--entryPoints.web.http.redirections.entryPoint.to=websecure"}, traefikArgs...), nil, map[string]string{"traefik.http.routers.a.rule": "Host(`a.test`)"})
	same(t, "to the same name", list(blocks(t, run(t, Edge, h.env()), "_")[0], "redirects"), "[$host]")
}

func TestWhatIsNotReadOfTraefikIsNamed(t *testing.T) {
	labels := map[string]string{"traefik.http.routers.a.rule": "Host(`a.test`)"}
	at := func(dest string) []map[string]any {
		return []map[string]any{{"Type": "bind", "Source": "/srv/t", "Destination": dest}}
	}
	for name, c := range map[string]struct {
		args   []string
		mounts []map[string]any
		want   string
	}{
		"labels are all there is":    {traefikArgs, at("/letsencrypt"), "[]"},
		"a file provider":            {append([]string{"--providers.file.directory=/dynamic"}, traefikArgs...), nil, "[--providers.file.directory]"},
		"another configuration file": {append([]string{"--configFile=/t.yml"}, traefikArgs...), nil, "[--configfile]"},
		"its configuration folder":   {traefikArgs, at("/etc/traefik"), "[/etc/traefik]"},
		"containers without a label": {traefikArgs[:1], nil, "[containers without a label]"},
		"no arguments":               {nil, nil, "[containers without a label,the configuration of Traefik]"},
		"a file beside it":           {traefikArgs, at("/traefik.yml"), "[/traefik.yml]"},
		"the socket of another":      {traefikArgs, []map[string]any{{"Type": "bind", "Source": "/run/user/1000/docker.sock", "Destination": "/var/run/docker.sock"}}, "[/run/user/1000/docker.sock]"},
		"another provider":           {append([]string{"--providers.redis.endpoints=r:6379"}, traefikArgs...), nil, "[--providers.redis.endpoints]"},
		"another Docker":             {append([]string{"--providers.docker.endpoint=tcp://10.0.0.5:2375"}, traefikArgs...), nil, "[--providers.docker.endpoint]"},
	} {
		same(t, name, unread(t, run(t, Edge, traefikHost(c.args, c.mounts, labels).env()), "traefik"), c.want)
	}
	h := composeHost(t) // labels, but no Traefik container
	same(t, "Traefik itself is not seen", unread(t, run(t, Edge, h.env()), "traefik"), "[the configuration of Traefik]")
}

func TestThePortsOfAnOdooAreSent(t *testing.T) {
	h := debianHost(t)
	h.files["/opt/acme/odoo.conf"] = "[options]\nhttp_port = 8069\ngevent_port = 8073\nlongpolling_port = 8074\n"
	f := sub(t, find(t, items(t, run(t, OdooFiles, h.env()), "configs"), "path", "/opt/acme/odoo.conf"), "fields")
	same(t, "gevent_port", f["gevent_port"], "8073")
	same(t, "longpolling_port", f["longpolling_port"], "8074")
}

func TestTheNewKeysCarryNoAddressAndNoSecret(t *testing.T) {
	h := nginxHost(map[string]string{"a": "server { server_name a.test; return 301 https://b.test/?token=" + secret + "; }" +
		"server { server_name c.test; location / { grpc_pass grpc://u:" + secret + "@b.test/" + secret + "; } }"})
	b, err := canonicaljson.Marshal(run(t, Edge, h.env()))
	if err != nil || strings.Contains(string(b), secret) {
		t.Errorf("%v: %s", err, b)
	}
}

// Every path of a site has to lead on: what the block serves itself is said as "unknown".
func TestASiteThatServesSomethingItselfSaysSo(t *testing.T) {
	const pass = "location / { proxy_pass http://127.0.0.1:8069; }"
	for conf, whole := range map[string]bool{
		"server_name a.test; " + pass:                                                                                            true,
		"server_name a.test; root /var/www; index index.html; " + pass:                                                           true, // no path gets there
		"server_name a.test; location ^~ / { proxy_pass http://127.0.0.1:8069; }":                                                true,
		"server_name a.test; if ($scheme = http) { return 301 https://$host$request_uri; } " + pass:                              true,
		"server_name a.test www.a.test; if ($host = www.a.test) { return 301 https://a.test$request_uri; } " + pass:              true,
		"server_name a.test; location /old { return 301 https://other.test/; } " + pass:                                          true,
		"server_name a.test; location = / { return 302 /web; } " + pass:                                                          true,
		"server_name a.test; location ~ /\\. { deny all; } " + pass:                                                              true,
		"server_name a.test; location ^~ /.well-known/acme-challenge/ { root /srv; } " + pass:                                    true,
		"server_name a.test; rewrite ^/shop$ /web/shop last; error_page 502 /down; " + pass:                                      true,
		"server_name a.test; location / { proxy_pass http://127.0.0.1:8069; location /x { proxy_pass http://127.0.0.1:8069; } }": true,
		"server_name a.test; location / { proxy_pass http://127.0.0.1:8069; limit_except GET { deny all; } }":                    true,

		"listen 80 default_server; root /srv/b; location /erp/ { proxy_pass http://127.0.0.1:8069; }":                              false,
		"server_name *.agency.test; root /srv/$host; location /odoo { proxy_pass http://127.0.0.1:8069; }":                         false,
		"server_name a.test b.test; root /srv/$host; location /odoo { proxy_pass http://127.0.0.1:8069; }":                         false,
		"server_name a.test; location /b { root /srv/b; } " + pass:                                                                 false,
		"server_name a.test; location /b { alias /srv/b/; } " + pass:                                                               false,
		"server_name a.test; location ~ /static/ { try_files $uri @o; } location @o { proxy_pass http://127.0.0.1:8069; } " + pass: false,
		"server_name a.test; location = /50x.html { root /srv; } error_page 502 /50x.html; " + pass:                                false,
		"server_name a.test; location /b { return 200 hi; } " + pass:                                                               false,
		"server_name a.test; if ($host = b.test) { return 200 hi; } " + pass:                                                       false,
		"server_name a.test; location /x { js_content m.f; } " + pass:                                                              false,
		"server_name a.test; location /x { stub_status; } " + pass:                                                                 false,
		"server_name a.test; location /x { } " + pass:                                                                              false,
		"server_name a.test; location / { proxy_pass http://127.0.0.1:8069; location /b { root /srv; } }":                          false,
		"server_name a.test; location / { if ($x) { proxy_pass http://127.0.0.1:8069; } }":                                         false,
		"server_name a.test; location / { proxy_pass http://127.0.0.1:8069; limit_except GET { js_content m.f; } }":                false,
		"server_name a.test; location ~ /\\. { allow 10.0.0.1; deny all; } " + pass:                                                false,
		"server_name a.test b.test; if ($host = b.test) { return 301 https://new.test; } " + pass:                                  false, // the visitors of b.test
		"server_name a.test; error_page 404 https://$x/; " + pass:                                                                  false,
		"server_name a.test; include snippets/b.conf; " + pass:                                                                     false,
		"server_name a.test; location /x { root /srv; include snippets/allow.conf; deny all; } " + pass:                            false,
		"server_name a.test; satisfy any; auth_basic x; location /x { root /srv; deny all; } " + pass:                              false,
	} {
		h := nginxHost(map[string]string{"a": "server { " + conf + " }", "/etc/nginx/snippets/b.conf": "location /b { root /srv; }", "/etc/nginx/snippets/allow.conf": "allow 10.0.0.1;"})
		want := "[127.0.0.1:8069]"
		if !whole {
			want = "[127.0.0.1:8069,unknown]"
		}
		same(t, conf, list(sites(t, run(t, Edge, h.env()))[0], "upstreams"), want)
	}
}

// What people really write around an Odoo: every directive here is one the reader knows.
func TestACommonNginxSiteForOdooLeadsToItAlone(t *testing.T) {
	out := run(t, Edge, nginxHost(map[string]string{"odoo": `
upstream odoo { server 127.0.0.1:8069; }
upstream odoo-chat { server 127.0.0.1:8072; }
server {
  listen 443 ssl http2; listen [::]:443 ssl http2; server_name erp.test www.erp.test;
  access_log /var/log/nginx/odoo.access.log; error_log /var/log/nginx/odoo.error.log;
  proxy_read_timeout 720s; proxy_connect_timeout 720s; proxy_send_timeout 720s; proxy_buffers 16 64k; proxy_buffer_size 128k;
  proxy_set_header X-Forwarded-Host $http_host; proxy_set_header X-Forwarded-Proto $scheme; proxy_set_header X-Real-IP $remote_addr;
  client_max_body_size 200m; keepalive_timeout 65; charset utf-8; set $x 1;
  add_header Strict-Transport-Security "max-age=31536000"; proxy_cookie_flags session_id samesite=lax secure;
  ssl_certificate /etc/letsencrypt/live/erp.test/fullchain.pem; ssl_certificate_key /etc/letsencrypt/live/erp.test/privkey.pem;
  include /etc/letsencrypt/options-ssl-nginx.conf; ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;
  gzip on; gzip_min_length 1100; gzip_types text/css application/json; gzip_proxied any;
  location / { proxy_redirect off; proxy_pass http://odoo; proxy_next_upstream error timeout; }
  location /websocket { proxy_pass http://odoo-chat; proxy_http_version 1.1; proxy_set_header Upgrade $http_upgrade; }
  location ~* /web/static/ { proxy_cache_valid 200 90m; proxy_buffering on; expires 864000; proxy_pass http://odoo; }
  location /web/database { allow 10.0.0.0/8; deny all; proxy_pass http://odoo; }
  location /web/login { limit_req zone=login burst=5; proxy_pass http://odoo; }
}`, "/etc/letsencrypt/options-ssl-nginx.conf": "ssl_session_cache shared:le_nginx_SSL:10m;\nssl_protocols TLSv1.2 TLSv1.3;\n"}).env())
	same(t, "both ports and nothing else", list(blocks(t, out, "erp.test")[0], "upstreams"), "[127.0.0.1:8069,127.0.0.1:8072]")
	same(t, "all of it was read", unread(t, out, "nginx"), "[]")
}

func TestACaddySiteThatServesSomethingItselfSaysSo(t *testing.T) {
	const pass = " reverse_proxy 127.0.0.1:8069\n"
	for conf, whole := range map[string]bool{
		"a.test {\n" + pass + "}": true,
		"a.test {\n encode gzip zstd\n log {\n  output file /var/log/caddy/a.log\n }\n header X-A b\n request_body {\n  max_size 200MB\n }\n @ws path /websocket\n reverse_proxy @ws 127.0.0.1:8069\n" +
			" reverse_proxy 127.0.0.1:8069 {\n  header_up X-Real-IP {remote_host}\n  transport http {\n   read_timeout 720s\n  }\n  lb_try_duration 5s\n  health_uri /web/health\n  flush_interval -1\n }\n}": true,
		"a.test {\n handle /ws* {\n " + pass + " }\n handle {\n " + pass + " }\n}":                            true,
		"a.test {\n redir /old https://other.test\n respond /x 404\n" + pass + "}":                            true,
		"a.test, www.a.test {\n @w host www.a.test\n redir @w https://a.test{uri}\n" + pass + "}":             true,
		"a.test {\n handle /.well-known/acme-challenge/* {\n  file_server\n }\n handle {\n " + pass + " }\n}": true,

		"*.agency.test {\n @a host a.agency.test\n handle @a {\n " + pass + " }\n @b host b.agency.test\n handle @b {\n  root * /srv/b\n  file_server\n }\n}": false,
		"a.test, b.test {\n root * /srv/b\n file_server\n reverse_proxy /web* 127.0.0.1:8069\n}":                                                              false,
		"a.test {\n handle /b* {\n  root * /srv/b\n  file_server\n }\n handle {\n " + pass + " }\n}":                                                          false,
		"a.test {\n reverse_proxy /web* 127.0.0.1:8069\n}":                                                                                                    false, // the rest is empty
		"a.test {\n handle /web* {\n " + pass + " }\n}":                                                                                                       false,
		"a.test {\n respond /b \"hi\"\n" + pass + "}":                                                                                                         false,
		"a.test {\n file_server /b/*\n" + pass + "}":                                                                                                          false,
		"a.test {\n handle_errors {\n  respond \"sorry\"\n }\n" + pass + "}":                                                                                  false,
		"a.test {\n reverse_proxy 127.0.0.1:8069 {\n  handle_response {\n   respond \"hi\"\n  }\n }\n}":                                                       false,
		"a.test, b.test {\n @b host b.test\n redir @b https://new.test\n" + pass + "}":                                                                        false,
	} {
		h := newHost()
		h.files[caddyFile] = conf
		want := "[127.0.0.1:8069]"
		if !whole {
			want = "[127.0.0.1:8069,unknown]"
		}
		same(t, conf, list(sites(t, run(t, Edge, h.env()))[0], "upstreams"), want)
	}
}

// Traefik passes everything on; only a kind of service SHISO does not read may lead elsewhere.
func TestATraefikServiceThatIsNoContainerIsUnknown(t *testing.T) {
	const r = "traefik.http.routers.a."
	for _, option := range []string{"weighted.services[0].name", "mirroring.service", "failover.service"} {
		h := traefikHost(traefikArgs, nil, map[string]string{r + "rule": "Host(`a.test`)", r + "service": "w", "traefik.http.services.w." + option: "other@docker"})
		same(t, option, list(blocks(t, run(t, Edge, h.env()), "a.test")[0], "upstreams"), "[unknown]")
	}
}

// Nginx serves an empty block on port 80, with the files of the http block.
func TestAnEmptyServerBlockIsASite(t *testing.T) {
	for _, empty := range []string{"server { }", "server {}", "server { # nothing\n }"} {
		out := run(t, Edge, nginxHost(map[string]string{"a": "server { server_name a.test; location / { proxy_pass http://127.0.0.1:8069; } }\n" + empty}).env())
		b := blocks(t, out, "_")[0]
		same(t, empty, list(b, "upstreams")+" "+list(b, "redirects"), "absent absent")
	}
	h := newHost()
	h.files[caddyFile] = "a.test {\n reverse_proxy :8069\n}\n:80 {\n}\n"
	b := blocks(t, run(t, Edge, h.env()), ":80")[0]
	same(t, "Caddy", list(b, "upstreams")+" "+list(b, "redirects"), "absent absent")
}

// Traefik reads the name of an option in any letter case.
func TestTraefikOptionsInCapitalsAreUnderstood(t *testing.T) {
	for name, c := range map[string]struct {
		labels map[string]string
		site   string
		want   string // upstreams, unread
	}{
		"another service":  {map[string]string{"traefik.http.routers.a.rule": "Host(`b.test`)", "traefik.http.routers.a.Service": "other@docker"}, "b.test", "[other@docker] []"},
		"an address":       {map[string]string{"traefik.http.routers.a.rule": "Host(`b.test`)", "traefik.http.services.s.loadBalancer.server.URL": "http://10.0.0.9"}, "b.test", "[unknown] []"},
		"the rule":         {map[string]string{"traefik.http.routers.a.Rule": "Host(`b.test`)"}, "b.test", "absent []"},
		"all of the label": {map[string]string{"Traefik.HTTP.Routers.a.Rule": "Host(`b.test`)", "Traefik.Enable": "true"}, "b.test", "absent []"},
		"a name of its own": {map[string]string{"traefik.http.routers.Shop.rule": "Host(`b.test`)", "traefik.http.routers.Shop.service": "Web",
			"traefik.http.services.Web.loadBalancer.server.port": "8069"}, "b.test", "absent []"},
		"two that differ": {map[string]string{"traefik.http.routers.a.rule": "Host(`b.test`)", "traefik.http.routers.a.Rule": "Host(`b.test`) "}, "b.test", "absent [a label in two spellings]"},
	} {
		out := run(t, Edge, traefikHost(traefikArgs, nil, c.labels).env())
		same(t, name, list(blocks(t, out, c.site)[0], "upstreams")+" "+unread(t, out, "traefik"), c.want)
	}
}

// Nothing that stands beside an address leaves the server: a user name, a password, a token.
func TestSecretsInAProxysTargetsStayOnTheServer(t *testing.T) {
	const user = "PLANTEDuser"
	leaves := func(name string, h *fakeHost, keeps string) {
		t.Helper()
		b, err := canonicaljson.Marshal(run(t, Edge, h.env()))
		if err != nil || strings.Contains(string(b), secret) || strings.Contains(string(b), user) || !strings.Contains(string(b), keeps) {
			t.Errorf("%s: %v: %s", name, err, b)
		}
	}
	for _, target := range []string{
		"http://" + user + ":" + secret + "@h.test/x?token=" + secret, "http://" + user + "@h.test/x", "https://" + user + ":a/" + secret + "@h.test",
		"http://h.test/x?api_key=" + secret, "http://h.test/x?a=1&access_token=" + secret,
	} {
		conf := "server { server_name m.test; location / { proxy_pass " + target + "; } }"
		leaves("Nginx "+target, nginxHost(map[string]string{"a": conf}), "h.test")
		leaves("nginx.conf "+target, nginxHost(map[string]string{"/etc/nginx/nginx.conf": "http { " + conf + " }"}), "h.test")
		h := newHost()
		h.files[caddyFile] = "m.test {\n reverse_proxy " + target + "\n}"
		leaves("Caddy "+target, h, "h.test")
	}
	plain := []string{"http://auth:9000", "localhost:8069", "http://unix:/run/odoo.sock", "http://h.test/x?", "http://$backend"}
	same(t, "the others stay as written", csv(passTargets(plain)), strings.Join(plain, ","))
	h := newHost()
	h.files[caddyFile] = "m.test {\n reverse_proxy " + user + ":" + secret + "@h.test:80\n}"
	leaves("Caddy without a scheme", h, "h.test")
	for _, m := range []string{"Header(`X-Api-Key`, `" + secret + "`)", "Headers(`X-A`, `" + secret + ")`)", "HeaderRegexp(`X-A`, `" + secret + "`)",
		"Query(`token`, `" + secret + "`)", "Query(`token=" + secret + "`)", "QueryRegexp(`t`, `" + secret + "`)"} {
		leaves("Traefik "+m, traefikHost(traefikArgs, nil, map[string]string{"traefik.http.routers.a.rule": "Host(`a.test`) && " + m + " && PathPrefix(`/x`)"}), "PathPrefix(`/x`)")
	}
}

// An older platform refuses a scan for one unknown field in `probes`, and takes one in a route.
func TestWhatWasNotReadIsSaidWhereAnOlderPlatformTakesIt(t *testing.T) {
	h := nginxHost(map[string]string{"a": "server { server_name a.test; include /srv/x; }"})
	h.files[caddyFile] = "import /srv/y\n"
	h.setContainers(nil)
	out := run(t, Edge, h.env())
	for name, p := range sub(t, out, "probes") {
		if p.(M)["unread"] != nil {
			t.Errorf("the probe %s has the field", name)
		}
	}
	same(t, "nginx", unread(t, out, "nginx"), "[/srv/x]")
	same(t, "caddy", unread(t, out, "caddy"), "[import /srv/y]")
	same(t, "traefik", unread(t, out, "traefik"), "[the configuration of Traefik]")
}

func TestTheWorkersOfAnOdooAreSent(t *testing.T) {
	h := debianHost(t)
	h.files["/opt/acme/odoo.conf"] = "[options]\nworkers = 4\n"
	f := sub(t, find(t, items(t, run(t, OdooFiles, h.env()), "configs"), "path", "/opt/acme/odoo.conf"), "fields")
	same(t, "workers", f["workers"], "4")
}

// A name in a redirect may be a user with a password, and what looks like a port the rest of it.
func TestARedirectWithAUserOrAnOddPortNamesNoHost(t *testing.T) {
	const r, m = "traefik.http.routers.a.", "traefik.http.middlewares.w.redirectregex."
	for _, to := range []string{"https://u:" + secret + "@h.test/", "https://" + secret + "@h.test/", "https://u:7" + secret + "@h.test/", "https://h.test:" + secret + "/",
		"https://u:123/" + secret + "@h.test/", "https://h.test:/", "https://h.test:80a/", "https://h.test:123456/"} {
		caddy := newHost()
		caddy.files[caddyFile] = "a.test {\n redir " + to + "\n}\n"
		for kind, h := range map[string]*fakeHost{
			"nginx":   nginxHost(map[string]string{"a": "server { server_name a.test; return 301 " + to + "; }", "b": "server { server_name b.test; rewrite ^ " + to + " permanent; }"}),
			"caddy":   caddy,
			"traefik": traefikHost(traefikArgs, nil, map[string]string{r + "rule": "Host(`a.test`)", r + "service": "noop@internal", r + "middlewares": "w", m + "regex": "^https?://a.test/(.*)", m + "replacement": to}),
		} {
			out := run(t, Edge, h.env())
			for _, b := range sites(t, out) {
				same(t, kind+" "+to, list(b, "redirects"), "absent")
			}
			if strings.Contains(mustJSON(out), secret) {
				t.Errorf("%s sends the password in %s", kind, to)
			}
		}
	}
}

func TestATraefikRuleWithTooManyBracketsIsNotRead(t *testing.T) {
	rule := func(n int) string { return strings.Repeat("(", n) + "Host(`a.test`)" + strings.Repeat(")", n) }
	for n, want := range map[int]bool{0: true, 1: true, 32: true, 33: false, 200_000: false} {
		began := time.Now()
		if got := onlyHosts(rule(n)); got != want {
			t.Errorf("%d brackets: %v, want %v", n, got, want)
		}
		if took := time.Since(began); took > 2*time.Second {
			t.Errorf("%d brackets took %s", n, took)
		}
	}
	if !onlyHosts(strings.Repeat("(Host(`a.test`)) || ", 100) + "Host(`b.test`)") {
		t.Error("brackets beside each other are not levels")
	}
}

func TestManyTraefikRoutersOfOneContainerAreReadInTime(t *testing.T) {
	labels := map[string]string{}
	for i := range 4000 {
		n := strconv.Itoa(i)
		labels["traefik.http.routers.r"+n+".rule"] = "Host(`a.test`)"
		labels["traefik.http.routers.r"+n+".service"] = "noop@internal"
		labels["traefik.http.services.s"+n+".loadbalancer.server.port"] = "80"
	}
	began := time.Now()
	run(t, Edge, traefikHost(traefikArgs, nil, labels).env())
	if took := time.Since(began); took > 5*time.Second {
		t.Errorf("took %s", took)
	}
}

func TestALongPatternIsReadOnceHoweverOftenAMiddlewareIsNamed(t *testing.T) {
	labels := map[string]string{
		"traefik.http.routers.r.rule": "Host(`a.test`)", "traefik.http.routers.r.service": "noop@internal",
		"traefik.http.routers.r.middlewares":                   strings.Repeat("w,", 50_000),
		"traefik.http.middlewares.w.redirectregex.regex":       "^" + strings.Repeat("a", 100_000),
		"traefik.http.middlewares.w.redirectregex.replacement": "https://b.test/",
	}
	began := time.Now()
	run(t, Edge, traefikHost(traefikArgs, nil, labels).env())
	if took := time.Since(began); took > 5*time.Second {
		t.Errorf("took %s", took)
	}
}

func TestAScanOutOfTimeIsNoShorterScan(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	h := traefikHost(traefikArgs, nil, map[string]string{"traefik.http.routers.a.rule": "Host(`a.test`)"})
	for name, probe := range map[string]func(context.Context, Env) (M, error){"edge": Edge, "compose": Compose} {
		if out, err := probe(ctx, h.env()); err == nil {
			t.Errorf("%s answers %v", name, out)
		}
	}
}

func TestAMountThatMayHoldTraefiksConfigurationIsNamed(t *testing.T) {
	labels := map[string]string{"traefik.http.routers.a.rule": "Host(`a.test`)"}
	at := func(source, destination string) []map[string]any {
		return []map[string]any{{"Type": "bind", "Source": source, "Destination": destination}}
	}
	for _, c := range [][3]string{
		{"/srv/t", "/", "[/]"}, {"/srv/t", "/root", "[/root]"}, {"/srv/t", "/root/.config", "[/root/.config]"}, {"/srv/t", "/.config", "[/.config]"},
		{"/srv/t", "/etc", "[/etc]"}, {"/srv/t", "/etc/traefik/dynamic", "[/etc/traefik/dynamic]"},
		{"/srv/t.sock", "/run/docker.sock", "[/srv/t.sock]"}, {"/srv/t.sock", "/var/run/docker.sock", "[/srv/t.sock]"}, {"/srv/t", "/run", "[/srv/t]"}, {"", "/run", "[/run]"}, {"/srv/t", "/var/run", "[/srv/t]"},
		{"/var/run/docker.sock", "/run/docker.sock", "[]"}, {"/run", "/var/run", "[]"}, {"/srv/acme", "/letsencrypt", "[]"}, {"/srv/logs", "/var/log/traefik", "[]"}, {"/srv/t", "/root/.ssh", "[]"},
	} {
		same(t, c[1], unread(t, run(t, Edge, traefikHost(traefikArgs, at(c[0], c[1]), labels).env()), "traefik"), c[2])
	}
	h := traefikHost(traefikArgs, at("/srv/t", "/work"), labels)
	id := "/containers/a1b2c3d4e5f6" + strings.Repeat("0", 52) + "/json"
	h.docker[id] = strings.Replace(h.docker[id], `"Config":{`, `"Config":{"WorkingDir":"/work",`, 1)
	same(t, "the working folder", unread(t, run(t, Edge, h.env()), "traefik"), "[/work]")
	h = traefikHost(traefikArgs, at("/srv/t", "/cfg"), labels)
	h.docker[id] = strings.Replace(h.docker[id], `"Env":null`, `"Env":["XDG_CONFIG_HOME=/cfg"]`, 1)
	same(t, "a folder named by a variable", unread(t, run(t, Edge, h.env()), "traefik"), "[/cfg]")
}

// Anybody's container can have such a name; the one that serves the sites is reached from outside.
func TestOnlyATraefikReachedFromOutsideIsTheProxy(t *testing.T) {
	labels := map[string]string{"traefik.http.routers.a.rule": "Host(`a.test`)"}
	const all = "/containers/json?all=true"
	h := traefikHost(traefikArgs, nil, labels)
	same(t, "a published port", unread(t, run(t, Edge, h.env()), "traefik"), "[]")
	h.docker[all] = strings.ReplaceAll(h.docker[all], `"PublicPort":18069`, `"PublicPort":0`)
	same(t, "no published port", unread(t, run(t, Edge, h.env()), "traefik"), "[the configuration of Traefik]")
	h.docker[all] = strings.Replace(h.docker[all], `"edge_default"`, `"host"`, 1)
	same(t, "the server's network", unread(t, run(t, Edge, h.env()), "traefik"), "[]")
}

func TestContainersBeyondTheLimitAreCounted(t *testing.T) {
	var cs []fakeContainer
	for i := range 600 {
		cs = append(cs, fakeContainer{id: fmt.Sprintf("%012x", i), project: "p" + strconv.Itoa(i), service: "s", image: "x"})
	}
	h := newHost()
	h.setContainers(cs)
	list := run(t, Compose, h.env())["containers"].(M)
	same(t, "count", fmt.Sprint(list["count"], list["truncated"]), "600 true")
}

// Eight files that include the next one 20 times: each alone is small, all together are not.
func TestFilesThatIncludeEachOtherManyTimesEnd(t *testing.T) {
	files, caddy := map[string]string{"a": "server { server_name a.test; include snippets/0.conf; location / { proxy_pass http://127.0.0.1:8069; } }"}, ""
	for i := range 7 {
		files[fmt.Sprintf("/etc/nginx/snippets/%d.conf", i)] = strings.Repeat(fmt.Sprintf("include snippets/%d.conf;\n", i+1), 20)
		caddy += fmt.Sprintf("(s%d) {\n%s}\n", i, strings.Repeat(fmt.Sprintf("\timport s%d\n", i+1), 20))
	}
	files["/etc/nginx/snippets/7.conf"] = "gzip on;"
	h := nginxHost(files)
	h.files["/etc/caddy/Caddyfile"] = caddy + "(s7) {\n\tencode gzip\n}\nb.test {\n\timport s0\n\treverse_proxy 127.0.0.1:8069\n}\n"
	out := run(t, Edge, h.env())
	for _, kind := range []string{"nginx", "caddy"} {
		if len(unread(t, out, kind)) < 3 { // more than "[]"
			t.Errorf("%s: what was left out is not named", kind)
		}
	}
}

func TestSecretsOfAProxyInRareSpellingsStayOnTheServer(t *testing.T) {
	h := nginxHost(map[string]string{"a": "server { server_name a.test; location / { proxy_pass http://127.0.0.1:8069/x?sig=" + secret + "; } }"})
	h.files["/etc/caddy/Caddyfile"] = "{$SITE:" + secret + "} {\n\treverse_proxy 127.0.0.1:{$PORT:" + secret + "}\n}\n"
	if s := fmt.Sprint(run(t, Edge, h.env())); strings.Contains(s, secret) || !strings.Contains(s, "{$SITE}") {
		t.Errorf("%s", s)
	}
	for _, rule := range []string{"Header (`X-Key`, `" + secret + "`)", "Host(`a.test`) && HeaderRegexp  (`X-Key`, `" + secret + "`)"} {
		if s := ruleText(rule); strings.Contains(s, secret) {
			t.Errorf("%s", s)
		}
	}
}
