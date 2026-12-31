package jobs

import (
	"errors"
	"fmt"
	"path/filepath"
	"strconv"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/discover"
)

// odooSettings is what a backup needs to know of a running Odoo.
type odooSettings struct {
	DataDir, Socket, Role string
	Port                  int
	Databases             []string // db_name; none: Odoo serves every database its role owns
}

func (s odooSettings) String() string {
	return fmt.Sprint(s.DataDir, " ", s.Socket, " ", s.Port, " ", s.Role)
}

// option is the value of a command-line option of Odoo's, in every spelling its parser takes.
func option(argv []string, short, long string) string {
	value := ""
	for i, a := range argv {
		switch {
		case (a == long || short != "" && a == short) && i+1 < len(argv):
			value = argv[i+1]
		case strings.HasPrefix(a, long+"="):
			value = a[len(long)+1:]
		case short != "" && strings.HasPrefix(a, short) && !strings.HasPrefix(a, "--"):
			if v := strings.TrimPrefix(a, short); v != "" {
				value = v
			}
		}
	}
	return value
}

// configPath is the odoo.conf the process was started with, "" when it names none by its full path.
func configPath(argv []string) string {
	if p := option(argv, "-c", "--config"); strings.HasPrefix(p, "/") {
		return p
	}
	return ""
}

// settings are what the running Odoo uses: its command line first, then its file, then the default.
func settings(argv []string, conf []byte, user, defaultData string) (odooSettings, error) {
	s, err := readSettings(argv, conf, user, defaultData)
	if err == nil && !filepath.IsAbs(s.Socket) {
		return s, errors.New("db_host names another server: only a PostgreSQL on this server can be backed up by this job")
	}
	return s, err
}

// shortened is an option that Odoo's parser completes to one that is read here, "" without one.
func shortened(argv []string) string {
	for _, a := range argv {
		name, _, _ := strings.Cut(a, "=")
		for _, long := range []string{"--config", "--database", "--db_user", "--db_host", "--db_port", "--data-dir"} {
			if len(name) > 2 && name != long && strings.HasPrefix(long, name) {
				return name
			}
		}
	}
	return ""
}

// readSettings is settings also for a database on another server, whose name is then in Socket.
func readSettings(argv []string, conf []byte, user, defaultData string) (odooSettings, error) {
	if name := shortened(argv); name != "" {
		return odooSettings{}, fmt.Errorf("its command has the shortened option %s: write the option in full", name)
	}
	opts := discover.ParseOptions(conf)
	get := func(key, short, long string) string {
		v := option(argv, short, long)
		if v == "" {
			if v = opts[key]; v == "false" {
				return ""
			}
		}
		if v == "False" || v == "None" {
			return ""
		}
		return v
	}
	s := odooSettings{DataDir: get("data_dir", "-D", "--data-dir"), Socket: get("db_host", "", "--db_host"), Role: get("db_user", "-r", "--db_user"), Port: 5432}
	if s.DataDir == "" {
		s.DataDir = defaultData
	}
	if s.Role == "" {
		s.Role = user
	}
	if s.Role == "postgres" { // the hint of "job allow" would let the client's user log in as this one
		return s, fmt.Errorf("the database role is postgres, a superuser, with which Odoo itself does not start: give Odoo a role of its own")
	}
	switch s.Socket {
	case "", "localhost", "127.0.0.1", "::1", "/var/run/postgresql": // the server on this machine, through its socket
		s.Socket = "/run/postgresql"
	}
	for _, d := range strings.Split(get("db_name", "-d", "--database"), ",") {
		if d = strings.TrimSpace(d); d != "" {
			s.Databases = append(s.Databases, d)
		}
	}
	// A value that goes on in the next line holds what stands there, which can be a password: it is not taken as a name.
	for _, v := range append([]string{s.DataDir}, s.Databases...) {
		if strings.Contains(v, "\n") {
			return s, errors.New("db_name or data_dir goes on in the next line: write other options from the start of a line")
		}
	}
	if p := get("db_port", "", "--db_port"); p != "" {
		n, err := strconv.Atoi(p)
		if err != nil {
			return s, errors.New("db_port is not a number")
		}
		s.Port = n
	}
	return s, nil
}
