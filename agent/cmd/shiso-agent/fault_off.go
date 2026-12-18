//go:build !a7test

package main

// faultHook is the fault-injection point of the A7 acceptance builds (fault_a7test.go). Release
// builds have none.
func faultHook() func(string) error { return nil }
