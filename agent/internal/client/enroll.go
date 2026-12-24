package client

import (
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"regexp"

	"github.com/shiso-dev/shiso/agent/internal/signing"
	"github.com/shiso-dev/shiso/agent/internal/state"
)

const (
	enrollPath  = "/agent/v1/enroll"
	rotatePath  = "/agent/v1/keys/rotate"
	enrollKeyID = "enroll"
)

var (
	tokenRe   = regexp.MustCompile(`^[A-Za-z0-9_-]{43}$`)
	agentIDRe = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)
)

// ValidToken reports whether s has the shape of an enrolment token (agent-v1.md section 6.1).
func ValidToken(s string) bool { return tokenRe.MatchString(s) }

// Enroll exchanges the single-use token for an agent ID (section 6.1). The client must have been
// built with AgentID "enroll" and the key to enrol; the key itself signs the request, which is
// the proof of possession (section 4.5). The key must already be on disk: a repeat of the same
// (token, key, machine ID) is answered with the same agent ID.
func (c *Client) Enroll(ctx context.Context, token string) (string, error) {
	if c.AgentID != enrollKeyID {
		return "", fmt.Errorf("an enrolling client is built with AgentID %q", enrollKeyID)
	}
	fields := map[string]any{
		"token":         token,
		"public_key":    base64.StdEncoding.EncodeToString(c.Key.Public().(ed25519.PublicKey)),
		"machine_id":    c.MachineID,
		"agent_version": c.AgentVersion,
		"protocol":      c.Protocol,
	}
	if c.PreviousURL != "" { // an older platform refuses a field it does not know
		fields["previous_platform_url"] = c.PreviousURL
	}
	body, _ := json.Marshal(fields)
	r, err := c.call(ctx, "POST", enrollPath, body)
	if err != nil {
		return "", err
	}
	var er struct {
		AgentID string `json:"agent_id"`
	}
	if err := json.Unmarshal(r.body, &er); err != nil || !agentIDRe.MatchString(er.AgentID) {
		return "", fmt.Errorf("enrolment response is not the documented JSON (no valid agent_id)")
	}
	return er.AgentID, nil
}

// RotateKey asks the platform to replace this client's key with newKey (section 6.5). The request is
// signed by the current key and carries a proof by the new one; afterwards the current key is refused.
func (c *Client) RotateKey(ctx context.Context, newKey ed25519.PrivateKey) error {
	newPublic := state.PublicKey(newKey)
	message := signing.RotationMessage(c.AgentID, state.PublicKey(c.Key), newPublic)
	body, _ := json.Marshal(map[string]string{"new_public_key": newPublic, "proof": signing.RotationProof(newKey, message)})
	_, err := c.call(ctx, "POST", rotatePath, body)
	return err
}
