// Package taskrun runs the tasks the platform issues (docs/protocol/agent-v1.md sections 7, 10,
// 11): it validates an envelope, journals it, takes the per-resource lock, runs the effect and
// reports each journal state back. This file is the Go form of schemas/task-envelope.json.
package taskrun

import (
	"encoding/json"
	"fmt"
	"regexp"
	"time"
	"unicode/utf8"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
)

const (
	maxEnvelopeBytes = 128 << 10
	maxMembers       = 256
	maxKeyChars      = 128
	maxStringChars   = 4096
	maxItems         = 256
	maxLifetime      = 24 * time.Hour
)

var (
	uuidRe      = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)
	typeRe      = regexp.MustCompile(`^[a-z][a-z0-9_]{0,31}(\.[a-z][a-z0-9_]{0,31}){1,3}$`)
	stepRe      = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`)
	sha256Re    = regexp.MustCompile(`^[0-9a-f]{64}$`)
	resourceRe  = regexp.MustCompile(`^[a-z][a-z0-9_]{0,31}:[A-Za-z0-9][A-Za-z0-9_.-]{0,126}$`)
	timestampRe = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$`)
)

// Envelope is a task envelope that passed validation.
type Envelope struct {
	TaskID, AgentID, Type, OperationID, StepID string
	Protocol, TypeVersion                      int
	Args                                       map[string]any
	ArgsSHA256, Resource, AuthorityRef         string
	Generation                                 uint64
	IssuedAt, ExpiresAt                        time.Time
}

// peek reads task_id and agent_id leniently, from a document that may not validate, so that a
// refusal can name the task and a task meant for another agent is recognised before anything else.
type peek struct {
	TaskID  string `json:"task_id"`
	AgentID string `json:"agent_id"`
}

func peekIDs(raw []byte) (taskID, agentID string) {
	var p peek
	if json.Unmarshal(raw, &p) != nil {
		return "", ""
	}
	if uuidRe.MatchString(p.TaskID) {
		taskID = p.TaskID
	}
	if uuidRe.MatchString(p.AgentID) {
		agentID = p.AgentID
	}
	return taskID, agentID
}

// ParseEnvelope applies agent-v1.md section 10.2 step 1: strict JSON (no duplicate keys, no
// floats, bounded depth), then the schema. The error text names the field, never its value.
func ParseEnvelope(raw []byte) (*Envelope, error) {
	if len(raw) > maxEnvelopeBytes {
		return nil, fmt.Errorf("the envelope is larger than %d bytes", maxEnvelopeBytes)
	}
	doc, err := canonicaljson.Parse(raw)
	if err != nil {
		return nil, err
	}
	m, ok := doc.(map[string]any)
	if !ok {
		return nil, fmt.Errorf("the envelope is not an object")
	}
	required := []string{"task_id", "agent_id", "protocol", "type", "type_version", "operation_id", "step_id",
		"args", "args_sha256", "resource", "fencing_generation", "authority_ref", "issued_at", "expires_at"}
	if len(m) != len(required) {
		for k := range m {
			if !contains(required, k) {
				return nil, fmt.Errorf("unexpected property %q", k)
			}
		}
	}
	for _, k := range required {
		if _, ok := m[k]; !ok {
			return nil, fmt.Errorf("missing property %q", k)
		}
	}
	var e Envelope
	var problems fieldCheck
	e.TaskID = problems.pattern(m, "task_id", uuidRe)
	e.AgentID = problems.pattern(m, "agent_id", uuidRe)
	e.OperationID = problems.pattern(m, "operation_id", uuidRe)
	e.StepID = problems.pattern(m, "step_id", stepRe)
	e.ArgsSHA256 = problems.pattern(m, "args_sha256", sha256Re)
	e.Resource = problems.pattern(m, "resource", resourceRe)
	e.AuthorityRef = problems.pattern(m, "authority_ref", resourceRe)
	e.Type = problems.pattern(m, "type", typeRe)
	if len(e.Type) > 100 {
		problems.add("type is longer than 100 characters")
	}
	e.Protocol = int(problems.integer(m, "protocol", 1, 65535))
	e.TypeVersion = int(problems.integer(m, "type_version", 1, 1000))
	e.Generation = uint64(problems.integer(m, "fencing_generation", 0, canonicaljson.MaxInt))
	issued := problems.pattern(m, "issued_at", timestampRe)
	expires := problems.pattern(m, "expires_at", timestampRe)
	if problems.err == nil {
		var e1, e2 error
		e.IssuedAt, e1 = time.Parse(time.RFC3339, issued)
		e.ExpiresAt, e2 = time.Parse(time.RFC3339, expires)
		switch {
		case e1 != nil || e2 != nil:
			problems.add("issued_at or expires_at is not a real instant")
		case !e.ExpiresAt.After(e.IssuedAt) || e.ExpiresAt.Sub(e.IssuedAt) > maxLifetime:
			problems.add("expires_at must be after issued_at and at most 24 hours later")
		}
	}
	if args, ok := m["args"].(map[string]any); !ok {
		problems.add("args is not an object")
	} else if err := checkArgs(args, 0); err != nil {
		problems.add("args: " + err.Error())
	} else {
		e.Args = args
	}
	if problems.err != nil {
		return nil, problems.err
	}
	return &e, nil
}

func contains(list []string, s string) bool {
	for _, v := range list {
		if v == s {
			return true
		}
	}
	return false
}

// fieldCheck keeps the first problem found.
type fieldCheck struct{ err error }

func (f *fieldCheck) add(msg string) {
	if f.err == nil {
		f.err = fmt.Errorf("%s", msg)
	}
}

func (f *fieldCheck) pattern(m map[string]any, key string, re *regexp.Regexp) string {
	s, ok := m[key].(string)
	if !ok || !re.MatchString(s) {
		f.add(key + " is missing or malformed")
		return ""
	}
	return s
}

func (f *fieldCheck) integer(m map[string]any, key string, lo, hi int64) int64 {
	n, ok := m[key].(int64)
	if !ok || n < lo || n > hi {
		f.add(key + " is not an integer in range")
		return 0
	}
	return n
}

// checkArgs is the schema's `value` definition: null, boolean, string (4096 characters), integer
// (the parser already limited it to +-(2^53-1) and refused floats), array (256 items), object
// (256 members, keys of 128 characters).
func checkArgs(v any, depth int) error {
	switch x := v.(type) {
	case nil, bool, int64:
		return nil
	case string:
		if utf8.RuneCountInString(x) > maxStringChars {
			return fmt.Errorf("a string is longer than %d characters", maxStringChars)
		}
	case []any:
		if len(x) > maxItems {
			return fmt.Errorf("an array has more than %d items", maxItems)
		}
		for _, item := range x {
			if err := checkArgs(item, depth+1); err != nil {
				return err
			}
		}
	case map[string]any:
		if len(x) > maxMembers {
			return fmt.Errorf("an object has more than %d members", maxMembers)
		}
		for k, item := range x {
			if utf8.RuneCountInString(k) > maxKeyChars {
				return fmt.Errorf("a key is longer than %d characters", maxKeyChars)
			}
			if err := checkArgs(item, depth+1); err != nil {
				return err
			}
		}
	default:
		return fmt.Errorf("unsupported value")
	}
	return nil
}
