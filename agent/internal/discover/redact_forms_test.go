package discover

import (
	"strings"
	"testing"
)

// Every form of a secret that a log line may hold, one case each; `leak` is what must not survive.
func TestRedactTextForms(t *testing.T) {
	for name, c := range map[string]struct{ in, leak string }{
		"alter role":                {`ERROR: statement: ALTER ROLE odoo PASSWORD 'hunter2x'`, "hunter2x"},
		"alter role encrypted":      {`STATEMENT: ALTER ROLE odoo WITH ENCRYPTED PASSWORD 'hunter2x'`, "hunter2x"},
		"create user with quote":    {`CREATE USER odoo PASSWORD 'it''s hunter2x'`, "hunter2x"},
		"quoted value with space":   {`connect password="two hunter2x words" host=db`, "hunter2x"},
		"single quoted spaces":      {`connect password='two hunter2x words' host=db`, "hunter2x"},
		"json quoted value":         {`{"password": "two hunter2x words"}`, "hunter2x"},
		"option with space":         {`pg_dump --password hunter2x -h db`, "hunter2x"},
		"option quoted":             {`pg_dump --password "hunter 2x" -h db`, "2x"},
		"pwd":                       {`dsn host=db pwd=hunter2x`, "hunter2x"},
		"suffix name":               {`DB_PASSWORD_PROD=hunter2x`, "hunter2x"},
		"suffix name colon":         {`odoo_db_secret_key_v2: hunter2x`, "hunter2x"},
		"cookie":                    {`Cookie: session_id=hunter2x; tz=UTC`, "hunter2x"},
		"set-cookie":                {`Set-Cookie: session_id=hunter2x; Path=/; HttpOnly`, "hunter2x"},
		"token in url userinfo":     {`git clone https://ghp_` + `hunter2xhunter2x@git.example.test/a/b`, "hunter2x"},
		"dsn password with slash":   {`postgres://odoo:hun/ter2x@db:5432/acme`, "ter2x"},
		"dsn password with at":      {`postgres://odoo:hun@ter2x@db:5432/acme`, "ter2x"},
		"pem block":                 {"-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEhunter2xAAAA\nBBBBhunter2x\n-----END RSA PRIVATE KEY-----", "hunter2x"},
		"pem block unterminated":    {"-----BEGIN " + "PRIVATE KEY-----\nMIIEhunter2xAAAA", "hunter2x"},
		"json inside json":          {`{"body": "{\"password\": \"two hunter2x words\"}"}`, "hunter2x"},
		"json twice inside json":    {`"{\\\"api_key\\\":\\\"hunter2x\\\"}"`, "hunter2x"},
		"quote inside inner json":   {`"{\"password\": \"it\\\"s-hunter2x\", \"b\": 1}"`, "hunter2x"},
		"quote inside json":         {`{"password": "it\"s hunter2x"}`, "hunter2x"},
		"backslash at the end":      {`dir password="hunter2x\" done`, "hunter2x"},
		"cookie inside json":        {`"{\"Cookie\": \"session_id=hunter2x\"}"`, "hunter2x"},
		"option inside json":        {`"pg_dump --password \"two hunter2x words\""`, "hunter2x"},
		"comma in the value":        {`password=ab,hunter2x host=db`, "hunter2x"},
		"name then value next line": {"password:\n    hunter2x\nnext", "hunter2x"},
	} {
		if got := RedactText(c.in); strings.Contains(got, c.leak) || !strings.Contains(got, "redacted") {
			t.Errorf("%s: %q -> %q", name, c.in, got)
		}
	}
}

// Ordinary Odoo, PostgreSQL and Nginx lines are left alone.
func TestRedactTextLeavesOrdinaryLines(t *testing.T) {
	for _, line := range []string{
		`2026-12-22 10:00:00,123 1 INFO acme odoo.addons.base.models.ir_cron: Job 'Mail: Fetchmail' done in 0.1s`,
		`2026-12-22 10:00:00,123 1 WARNING acme odoo.modules.loading: Some modules have inconsistent states, keyboard shortcuts`,
		`2026-12-22 10:00:00,123 1 INFO acme odoo.http: GET /web/webclient/load_menus HTTP/1.1 200 keyword=a passed=true`,
		`2026-12-22 10:00:00.123 UTC [412] odoo@acme LOG:  connection authorized: user=odoo database=acme application_name=odoo`,
		`2026-12-22 10:00:00.123 UTC [412] odoo@acme ERROR:  duplicate key value violates unique constraint "res_users_login_key"`,
		`2026-12-22 10:00:00.123 UTC [412] LOG:  password authentication failed for user "odoo"`,
		`10.0.0.1 - - [22/Dec/2026:10:00:00 +0000] "GET /web/login HTTP/1.1" 200 5123 "-" "Mozilla/5.0"`,
		`2026/12/22 10:00:00 [error] 12#12: *3 open() "/usr/share/nginx/html/x" failed (2: No such file), client: 10.0.0.1`,
		`ssh://git@git.example.test/shiso/shiso.git fetched, token count 5`,
	} {
		if got := RedactText(line); got != line {
			t.Errorf("over-redacted:\n  %q\n  %q", line, got)
		}
	}
}

// The log reader redacts many lines as one text and counts them, so no rule may drop a line end.
func TestRedactTextKeepsTheNumberOfLines(t *testing.T) {
	for _, in := range []string{
		"GET /basic\nabcdefghijkl", "Bearer\r\nabcdefghijkl tail",
		"-----BEGIN " + "PRIVATE KEY-----\nMIIEhunter2x\n-----END PRIVATE KEY-----\nnext", "password:\n    hunter2x\nnext",
	} {
		if got := RedactText(in); strings.Count(got, "\n") != strings.Count(in, "\n") || strings.Contains(got, "ter2x") {
			t.Errorf("%q -> %q", in, got)
		}
	}
}

// A line anybody can cause (a User-Agent, a failed statement) must not hide the lines after it.
func TestRedactTextDoesNotHideTheLinesAfterAHostileOne(t *testing.T) {
	for _, bad := range []string{`"GET / HTTP/1.1" 200 "-----BEGIN ` + `PRIVATE KEY-----"`, `"GET / HTTP/1.1" 200 "password '"`, `"GET / HTTP/1.1" 200 "password $$"`} {
		next := "2026-12-22 10:00:00,123 1 INFO acme odoo.http: the attacker's next request isn't hidden $$"
		got := RedactText(bad + "\n" + next + "\n" + next + "\n-----END PRIVATE KEY-----\n")
		if strings.Count(got, next) != 2 {
			t.Errorf("%q hides what follows: %q", bad, got)
		}
	}
	if got := RedactText("-----BEGIN RSA " + "PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,00\n\n\tMIIEhunter2x\n\tAAAA==\n-----END RSA PRIVATE KEY-----\nnext"); strings.Contains(got, "hunter2x") || !strings.HasSuffix(got, "\nnext") {
		t.Errorf("%q", got)
	}
}
