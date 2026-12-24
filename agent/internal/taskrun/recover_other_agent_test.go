package taskrun

import (
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/journal"
)

// A journal that came with another agent's folder: an order it had accepted is not carried out.
func TestRecoverRefusesAnOrderForAnotherAgent(t *testing.T) {
	r := newRig(t)
	raw := opts{n: 1, agent: agentB, gen: 1, args: map[string]any{"name": "other"}}.envelope()
	env, err := ParseEnvelope(raw)
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := r.j.Accept(journal.New{
		TaskID: env.TaskID, Type: env.Type, Resource: env.Resource, ArgsSHA256: env.ArgsSHA256,
		AuthorityRef: env.AuthorityRef, Generation: env.Generation, Mutation: true,
		ExpiresAt: env.ExpiresAt, Envelope: raw,
	}); err != nil {
		t.Fatal(err)
	}
	if err := r.e.Recover(); err != nil {
		t.Fatal(err)
	}
	if entry := r.settled(1); entry.Latest().State != journal.Rejected || entry.Latest().ErrorCode != "wrong_agent" {
		t.Errorf("the order was not refused as wrong_agent: %+v", entry.Latest())
	}
	if n := r.runs("other"); n != 0 {
		t.Errorf("it ran %d times", n)
	}
}
