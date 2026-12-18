//go:build a7test

package journal

import bolt "go.etcd.io/bbolt"

// A test-only schema 2, compiled in only with -tags a7test: the acceptance script builds a
// "broken new release" with it, so that the update path meets a journal that was migrated
// forward before the new binary failed (packet A7). It never ships.
func init() {
	steps = append(steps, func(tx *bolt.Tx) error {
		_, err := tx.CreateBucketIfNotExists([]byte("a7test_v2"))
		return err
	})
}
