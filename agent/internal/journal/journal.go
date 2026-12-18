// Package journal is the agent's local record of every task (docs/protocol/agent-v1.md section
// 10, decision 0020): a bbolt database with one transaction per state change. A task moves
// accepted -> started -> succeeded | failed, or is rejected; its entry is keyed by task_id and
// carries the transitions in order, each with a sequence number that rises across the whole
// journal and a flag saying whether the platform has acknowledged it.
//
// The per-resource highest fencing generation lives in the same file and is written in the same
// transaction that journals `started` (section 11), so a crash can never leave one without the
// other. The file is never truncated, only pruned of old settled entries (Prune); a schema version key refuses a newer file untouched.
package journal

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"sort"
	"strconv"
	"time"

	bolt "go.etcd.io/bbolt"
)

// Version is the schema this build ships: one more than the number of migration steps.
const Version = 1

// OpenTimeout bounds the wait for the file lock: bbolt's default waits forever when another
// process holds the file, which would hang the agent instead of failing it.
const OpenTimeout = 5 * time.Second

var (
	bucketMeta  = []byte("meta")
	bucketTasks = []byte("tasks")
	bucketFence = []byte("fence")
	bucketOpen  = []byte("open") // task ids that are not terminal or have an unacknowledged transition
	keyVersion  = []byte("journal_version")

	// ErrNewerVersion: the file was written by a newer agent. It is left exactly as it was.
	ErrNewerVersion = errors.New("the journal was written by a newer agent")
	ErrNotFound     = errors.New("no such task in the journal")
	ErrState        = errors.New("the task is not in a state that allows this transition")
)

// State is a journal state; the names are the protocol's.
type State string

const (
	Accepted  State = "accepted"
	Started   State = "started"
	Succeeded State = "succeeded"
	Failed    State = "failed"
	Rejected  State = "rejected"
)

// Terminal reports whether no transition can follow s.
func (s State) Terminal() bool { return s == Succeeded || s == Failed || s == Rejected }

// Transition is one journalled state change.
type Transition struct {
	State     State           `json:"state"`
	Seq       uint64          `json:"seq"`
	Output    json.RawMessage `json:"output,omitempty"` // a JSON object, only for succeeded and failed
	ErrorCode string          `json:"error_code,omitempty"`
	At        time.Time       `json:"at"`
	Acked     bool            `json:"acked,omitempty"`     // the platform answered 2xx, or the post was abandoned
	Abandoned bool            `json:"abandoned,omitempty"` // the platform refused it for good (404, 409, 400)
}

// Entry is everything the journal knows about one task.
type Entry struct {
	TaskID       string          `json:"task_id"`
	Type         string          `json:"type"`
	Resource     string          `json:"resource"`
	Generation   uint64          `json:"generation"`
	Mutation     bool            `json:"mutation"`
	ArgsSHA256   string          `json:"args_sha256"`
	AuthorityRef string          `json:"authority_ref,omitempty"`
	ExpiresAt    time.Time       `json:"expires_at"`
	Envelope     json.RawMessage `json:"envelope,omitempty"` // the validated envelope, to resume an accepted task
	Transitions  []Transition    `json:"transitions"`
}

// Latest is the newest transition.
func (e Entry) Latest() Transition { return e.Transitions[len(e.Transitions)-1] }

// Settled reports whether the entry is terminal and every transition is acknowledged.
func (e Entry) Settled() bool {
	if !e.Latest().State.Terminal() {
		return false
	}
	for _, t := range e.Transitions {
		if !t.Acked {
			return false
		}
	}
	return true
}

// New describes a task to journal. Mutation is the agent's own registry's answer, never the envelope's.
type New struct {
	TaskID, Type, Resource, ArgsSHA256, AuthorityRef string
	Generation                                       uint64
	Mutation                                         bool
	ExpiresAt                                        time.Time
	Envelope                                         []byte
}

// Outcome of Accept and Reject.
type Outcome int

const (
	Created    Outcome = iota // a new entry was written
	Replay                    // the task_id is journalled with the same args_sha256: nothing was written
	Conflict                  // the task_id is journalled with another args_sha256: nothing was written
	StaleFence                // a mutation below the resource's highest generation: a rejected entry was written
)

type Journal struct {
	db  *bolt.DB
	now func() time.Time
}

// Step migrates the schema from version N to N+1, where N is its position in steps counted from 1.
type Step func(tx *bolt.Tx) error

// steps are the migrations this build ships, in order: Version-1 of them (none yet). A build tag
// may append more to exercise the update path (step_a7test.go); production builds never do.
var steps []Step

// Open opens or creates the journal at path. An existing file is first read read-only: a newer
// schema returns ErrNewerVersion without the file having been opened for writing. An older one is
// migrated forward, every step and the version key in one write transaction, so a failing step
// leaves the file exactly as it was.
func Open(path string) (*Journal, error) { return openWith(path, steps) }

func openWith(path string, steps []Step) (*Journal, error) {
	target := 1 + len(steps)
	if _, err := os.Stat(path); err == nil {
		ro, err := bolt.Open(path, 0o600, &bolt.Options{ReadOnly: true, Timeout: OpenTimeout})
		if err != nil {
			return nil, fmt.Errorf("open journal %s: %w", path, err)
		}
		v, verr := readVersion(ro)
		ro.Close()
		if verr != nil {
			return nil, verr
		}
		if v > target {
			return nil, fmt.Errorf("%w: %s has schema %d, this agent understands %d", ErrNewerVersion, path, v, target)
		}
	}
	db, err := bolt.Open(path, 0o600, &bolt.Options{Timeout: OpenTimeout})
	if err != nil {
		return nil, fmt.Errorf("open journal %s: %w", path, err)
	}
	err = db.Update(func(tx *bolt.Tx) error {
		meta, err := tx.CreateBucketIfNotExists(bucketMeta)
		if err != nil {
			return err
		}
		for _, name := range [][]byte{bucketTasks, bucketFence, bucketOpen} {
			if _, err := tx.CreateBucketIfNotExists(name); err != nil {
				return err
			}
		}
		current := 0 // no version key: a fresh file, which starts at the newest schema
		if raw := meta.Get(keyVersion); raw != nil {
			if current, err = strconv.Atoi(string(raw)); err != nil || current < 1 {
				return fmt.Errorf("journal version %q is not a number", raw)
			}
			for v := current; v < target; v++ {
				if err := steps[v-1](tx); err != nil {
					return fmt.Errorf("migrating the journal from schema %d to %d: %w", v, v+1, err)
				}
			}
		}
		if current != target {
			return meta.Put(keyVersion, []byte(strconv.Itoa(target)))
		}
		return nil
	})
	if err != nil {
		db.Close()
		return nil, err
	}
	return &Journal{db: db, now: time.Now}, nil
}

// readVersion is 0 for a file with no version key (a fresh file, or one that is not ours).
func readVersion(db *bolt.DB) (int, error) {
	v := 0
	err := db.View(func(tx *bolt.Tx) error {
		if meta := tx.Bucket(bucketMeta); meta != nil {
			if raw := meta.Get(keyVersion); raw != nil {
				n, err := strconv.Atoi(string(raw))
				if err != nil {
					return fmt.Errorf("journal version %q is not a number", raw)
				}
				v = n
			}
		}
		return nil
	})
	return v, err
}

func (j *Journal) Close() error { return j.db.Close() }

func put(tx *bolt.Tx, e Entry) error {
	raw, err := json.Marshal(e)
	if err != nil {
		return err
	}
	if err := tx.Bucket(bucketTasks).Put([]byte(e.TaskID), raw); err != nil {
		return err
	}
	open := tx.Bucket(bucketOpen)
	if e.Settled() {
		return open.Delete([]byte(e.TaskID))
	}
	return open.Put([]byte(e.TaskID), []byte{1})
}

func load(tx *bolt.Tx, taskID string) (*Entry, error) {
	raw := tx.Bucket(bucketTasks).Get([]byte(taskID))
	if raw == nil {
		return nil, nil
	}
	var e Entry
	if err := json.Unmarshal(raw, &e); err != nil {
		return nil, fmt.Errorf("journal entry %s is unreadable: %w", taskID, err)
	}
	return &e, nil
}

func (j *Journal) transition(tx *bolt.Tx, e *Entry, state State, output []byte, code string) error {
	seq, err := tx.Bucket(bucketMeta).NextSequence()
	if err != nil {
		return err
	}
	t := Transition{State: state, Seq: seq, ErrorCode: code, At: j.now().UTC()}
	if len(output) > 0 {
		t.Output = output
	}
	e.Transitions = append(e.Transitions, t)
	return put(tx, *e)
}

func maxGeneration(tx *bolt.Tx, resource string) uint64 {
	if raw := tx.Bucket(bucketFence).Get([]byte(resource)); len(raw) == 8 {
		return binary.BigEndian.Uint64(raw)
	}
	return 0
}

// MaxGeneration is the highest fencing generation persisted for resource (0 when none).
func (j *Journal) MaxGeneration(resource string) (uint64, error) {
	var g uint64
	err := j.db.View(func(tx *bolt.Tx) error { g = maxGeneration(tx, resource); return nil })
	return g, err
}

func existing(tx *bolt.Tx, n New) (*Entry, Outcome, error) {
	e, err := load(tx, n.TaskID)
	if err != nil || e == nil {
		return nil, Created, err
	}
	if e.ArgsSHA256 == n.ArgsSHA256 {
		return e, Replay, nil
	}
	return e, Conflict, nil
}

func newEntry(n New) Entry {
	return Entry{
		TaskID: n.TaskID, Type: n.Type, Resource: n.Resource, Generation: n.Generation,
		Mutation: n.Mutation, ArgsSHA256: n.ArgsSHA256, AuthorityRef: n.AuthorityRef,
		ExpiresAt: n.ExpiresAt.UTC(), Envelope: n.Envelope,
	}
}

// create runs fn in one transaction on a task_id that is not journalled yet; for one that is, it
// writes nothing and reports Replay or Conflict.
func (j *Journal) create(n New, fn func(tx *bolt.Tx, e *Entry) (Outcome, error)) (Outcome, Entry, error) {
	var (
		out Outcome
		res Entry
	)
	err := j.db.Update(func(tx *bolt.Tx) error {
		e, o, err := existing(tx, n)
		if err != nil {
			return err
		}
		if e != nil {
			out, res = o, *e
			return nil
		}
		fresh := newEntry(n)
		if out, err = fn(tx, &fresh); err != nil {
			return err
		}
		res = fresh
		return nil
	})
	return out, res, err
}

// Accept journals a task as accepted, in one transaction: a task_id seen before is a Replay (same
// args_sha256) or a Conflict (another one) and nothing is written; a mutation below the stored
// generation is written as rejected / stale_fence (StaleFence); otherwise it is accepted.
func (j *Journal) Accept(n New) (Outcome, Entry, error) {
	return j.create(n, func(tx *bolt.Tx, e *Entry) (Outcome, error) {
		if n.Mutation && n.Generation < maxGeneration(tx, n.Resource) {
			return StaleFence, j.transition(tx, e, Rejected, nil, "stale_fence")
		}
		return Created, j.transition(tx, e, Accepted, nil, "")
	})
}

// Reject journals a refusal that happened before the task was accepted. A task_id that is
// already journalled is left alone (Replay or Conflict).
func (j *Journal) Reject(n New, code string) (Outcome, Entry, error) {
	return j.create(n, func(tx *bolt.Tx, e *Entry) (Outcome, error) {
		return Created, j.transition(tx, e, Rejected, nil, code)
	})
}

// Refuse turns an accepted task into rejected (lock_timeout, expired found late).
func (j *Journal) Refuse(taskID, code string) (Entry, error) {
	return j.step(taskID, func(tx *bolt.Tx, e *Entry) error {
		if e.Latest().State != Accepted {
			return ErrState
		}
		return j.transition(tx, e, Rejected, nil, code)
	})
}

// StartResult: Refused is empty when the task started, else the code it was rejected with.
type StartResult struct {
	Entry   Entry
	Refused string
}

// Start journals `started` and persists max(generation) for a mutation, in one transaction. The
// caller holds the resource lock. A generation that has become stale, or a task that expired
// while waiting for the lock, is refused (accepted -> rejected) instead.
func (j *Journal) Start(taskID string, now time.Time) (StartResult, error) {
	var res StartResult
	entry, err := j.step(taskID, func(tx *bolt.Tx, e *Entry) error {
		if e.Latest().State != Accepted {
			return ErrState
		}
		refuse := func(code string) error {
			res.Refused = code
			return j.transition(tx, e, Rejected, nil, code)
		}
		stored := maxGeneration(tx, e.Resource)
		switch {
		case !now.Before(e.ExpiresAt):
			return refuse("expired")
		case e.Mutation && e.Generation < stored:
			return refuse("stale_fence")
		case e.Mutation && e.Generation > stored:
			var raw [8]byte
			binary.BigEndian.PutUint64(raw[:], e.Generation)
			if err := tx.Bucket(bucketFence).Put([]byte(e.Resource), raw[:]); err != nil {
				return err
			}
		}
		return j.transition(tx, e, Started, nil, "")
	})
	res.Entry = entry
	return res, err
}

// Finish journals the terminal state of a started task. output is a JSON object or empty.
func (j *Journal) Finish(taskID string, state State, output []byte, code string) (Entry, error) {
	if state != Succeeded && state != Failed {
		return Entry{}, fmt.Errorf("%s is not a state a started task can finish in", state)
	}
	return j.step(taskID, func(tx *bolt.Tx, e *Entry) error {
		if e.Latest().State != Started {
			return ErrState
		}
		return j.transition(tx, e, state, output, code)
	})
}

func (j *Journal) step(taskID string, fn func(*bolt.Tx, *Entry) error) (Entry, error) {
	var res Entry
	err := j.db.Update(func(tx *bolt.Tx) error {
		e, err := load(tx, taskID)
		if err != nil {
			return err
		}
		if e == nil {
			return ErrNotFound
		}
		if err := fn(tx, e); err != nil {
			return err
		}
		res = *e
		return nil
	})
	return res, err
}

// Ack records that the platform has the transition with this sequence number, or refused it for
// good (abandoned). A settled entry leaves the open set.
func (j *Journal) Ack(taskID string, seq uint64, abandoned bool) error {
	_, err := j.step(taskID, func(tx *bolt.Tx, e *Entry) error {
		for i := range e.Transitions {
			if e.Transitions[i].Seq == seq {
				e.Transitions[i].Acked, e.Transitions[i].Abandoned = true, abandoned
				return put(tx, *e)
			}
		}
		return ErrNotFound
	})
	return err
}

// Get returns one entry.
func (j *Journal) Get(taskID string) (Entry, error) {
	var res Entry
	err := j.db.View(func(tx *bolt.Tx) error {
		e, err := load(tx, taskID)
		if err != nil {
			return err
		}
		if e == nil {
			return ErrNotFound
		}
		res = *e
		return nil
	})
	return res, err
}

// Unsettled returns the entries that are not terminal or still have an unacknowledged
// transition, oldest first (by their first sequence number).
func (j *Journal) Unsettled() ([]Entry, error) {
	var res []Entry
	err := j.db.View(func(tx *bolt.Tx) error {
		return tx.Bucket(bucketOpen).ForEach(func(k, _ []byte) error {
			e, err := load(tx, string(k))
			if err != nil {
				return err
			}
			if e != nil {
				res = append(res, *e)
			}
			return nil
		})
	})
	sort.Slice(res, func(a, b int) bool { return res[a].Transitions[0].Seq < res[b].Transitions[0].Seq })
	return res, err
}

// ReadAll opens the journal file at path read-only and returns every entry, oldest first, and its
// schema version. It never writes, so it can inspect a copy or a snapshot of any schema.
func ReadAll(path string) ([]Entry, int, error) {
	db, err := bolt.Open(path, 0o600, &bolt.Options{ReadOnly: true, Timeout: OpenTimeout})
	if err != nil {
		return nil, 0, fmt.Errorf("open journal %s: %w", path, err)
	}
	defer db.Close()
	version, err := readVersion(db)
	if err != nil {
		return nil, 0, err
	}
	var res []Entry
	err = db.View(func(tx *bolt.Tx) error {
		tasks := tx.Bucket(bucketTasks)
		if tasks == nil {
			return nil
		}
		return tasks.ForEach(func(k, _ []byte) error {
			e, err := load(tx, string(k))
			if err != nil {
				return err
			}
			res = append(res, *e)
			return nil
		})
	})
	sort.Slice(res, func(a, b int) bool { return res[a].Transitions[0].Seq < res[b].Transitions[0].Seq })
	return res, version, err
}

// Prune deletes the settled entries whose last transition is older than before and returns how
// many it removed. The fence bucket, unfinished entries and entries with an unacknowledged
// transition are never touched, so the fencing generations survive. bbolt reuses the freed pages.
func (j *Journal) Prune(before time.Time) (int, error) {
	var old [][]byte
	err := j.db.Update(func(tx *bolt.Tx) error {
		tasks := tx.Bucket(bucketTasks)
		err := tasks.ForEach(func(k, _ []byte) error {
			e, err := load(tx, string(k))
			if err != nil {
				return err
			}
			if e.Settled() && e.Latest().At.Before(before) {
				old = append(old, append([]byte(nil), k...))
			}
			return nil
		})
		for _, k := range old {
			if err != nil {
				break
			}
			err = tasks.Delete(k)
		}
		return err
	})
	if err != nil {
		return 0, err
	}
	return len(old), nil
}
