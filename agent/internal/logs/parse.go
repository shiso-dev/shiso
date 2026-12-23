package logs

import (
	"encoding/json"
	"regexp"
	"strconv"
	"strings"
	"time"
)

var (
	odooSev  = regexp.MustCompile(`^\S+ \S+ \d+ (DEBUG|INFO|WARNING|ERROR|CRITICAL) `)
	pgSev    = regexp.MustCompile(`\[\d+\] (?:\S+@\S+ )?(DEBUG\d?|LOG|INFO|NOTICE|WARNING|ERROR|FATAL|PANIC):`)
	nginxSev = regexp.MustCompile(`^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d \[(debug|info|notice|warn|error|crit|alert|emerg)\]`)
	zoneRe   = regexp.MustCompile(`^[.,]?\d*([+-])(\d\d):?(\d\d)`) // what the platform takes for a zone too
	accessAt = regexp.MustCompile(`^\[(\d\d/[A-Z][a-z]{2}/\d{4}:\d\d:\d\d:\d\d [+-]\d{4})\] ?`)
)

var severityWords = map[string]string{
	"DEBUG": "debug", "INFO": "info", "LOG": "info", "NOTICE": "info", "WARNING": "warning", "ERROR": "error",
	"CRITICAL": "critical", "FATAL": "critical", "PANIC": "critical",
	"debug": "debug", "info": "info", "notice": "info", "warn": "warning", "error": "error", "crit": "critical", "alert": "critical", "emerg": "critical",
}

// Severity reads Odoo's, PostgreSQL's and Nginx's formats; any other line is "unknown".
func Severity(line string) string {
	for _, re := range []*regexp.Regexp{odooSev, pgSev, nginxSev} {
		if m := re.FindStringSubmatch(line); m != nil {
			if s, ok := severityWords[strings.TrimRight(m[1], "0123456789")]; ok {
				return s
			}
			return "debug" // DEBUG1 to DEBUG5
		}
	}
	return "unknown"
}

// journalSeverity maps syslog priorities 0 to 7.
func journalSeverity(p string) string {
	switch n, _ := strconv.Atoi(p); {
	case p == "":
		return ""
	case n <= 2:
		return "critical"
	case n == 3:
		return "error"
	case n == 4:
		return "warning"
	case n <= 6:
		return "info"
	}
	return "debug"
}

// LineTime is the time a line starts with, in Unix milliseconds, or 0. Odoo, PostgreSQL and Nginx
// write `2026-12-22 10:00:00,123`, `2026/12/22 10:00:00` or `[22/Dec/2026:10:00:00 +0000]`, Caddy and
// Traefik a JSON object; a timestamp without a zone (`Z`, `+02:00`) right after it is taken as UTC.
func LineTime(s string) int64 {
	if strings.HasPrefix(s, "{") {
		return jsonTime(s)
	}
	if len(s) >= 19 && (s[4] == '-' || s[4] == '/') && s[7] == s[4] && (s[10] == ' ' || s[10] == 'T') {
		t, err := time.Parse("2006-01-02 15:04:05", strings.ReplaceAll(s[:10], "/", "-")+" "+s[11:19])
		if err != nil {
			return 0
		}
		ms := int64(0)
		if len(s) >= 23 && (s[19] == ',' || s[19] == '.') {
			ms, _ = strconv.ParseInt(s[20:23], 10, 64)
		}
		if m := zoneRe.FindStringSubmatch(s[19:]); m != nil {
			hours, _ := strconv.ParseInt(m[2], 10, 64)
			minutes, _ := strconv.ParseInt(m[3], 10, 64)
			if offset := (hours*60 + minutes) * 60_000; m[1] == "+" {
				ms -= offset
			} else {
				ms += offset
			}
		}
		return t.UnixMilli() + ms
	}
	return accessTime(s)
}

// jsonTime is the time in a JSON line: Caddy's `ts`, or `StartUTC` or `time` of Traefik. Only a member of
// the outermost object counts, as what lies deeper is the visitor's. The end of the line may be missing.
func jsonTime(s string) int64 {
	d := json.NewDecoder(strings.NewReader(s))
	if t, err := d.Token(); err != nil || t != json.Delim('{') {
		return 0
	}
	for d.More() {
		name, err := d.Token()
		var value any
		if err != nil || d.Decode(&value) != nil {
			return 0
		}
		if name != "ts" && name != "StartUTC" && name != "time" {
			continue
		}
		switch v := value.(type) {
		case float64: // Unix seconds; a larger number is in another unit
			if v > 0 && v < 1e11 {
				return int64(v * 1000)
			}
		case string:
			for _, layout := range []string{time.RFC3339, "2006-01-02T15:04:05Z0700"} {
				if t, err := time.Parse(layout, v); err == nil {
					return t.UnixMilli()
				}
			}
		}
		return 0
	}
	return 0
}

// accessTime is the date the web server wrote in an access line: `address - user [date] "request"`.
// What follows the first quote is the visitor's, and so is the user name. So the date is the line's
// first word, the only bracket before the quote, or the one right before the quote.
func accessTime(s string) int64 {
	head, _, _ := strings.Cut(s, `"`)
	first, last := strings.IndexByte(head, '['), strings.LastIndexByte(head, '[')
	if first == 0 {
		last = 0
	}
	m := accessAt.FindStringSubmatch(head[max(last, 0):])
	if m == nil || first != last && m[0] != head[last:] {
		return 0
	}
	t, err := time.Parse("02/Jan/2006:15:04:05 -0700", m[1])
	if err != nil {
		return 0
	}
	return t.UnixMilli()
}
