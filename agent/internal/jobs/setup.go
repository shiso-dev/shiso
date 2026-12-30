package jobs

import (
	"errors"
	"io"
)

const machineFile = "/etc/machine-id"

func (s server) runSetup(w io.Writer) int { return 1 }

func (s server) last(out io.Writer) error { return errors.New("not built") }
