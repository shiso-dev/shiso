package deploy

import (
	"bytes"
	"errors"
	"fmt"
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/shiso-dev/shiso/agent/internal/release"
)

// ErrConf is the refusal of an odoo.conf in which SHISO cannot change the folders. What stands behind it names a line or
// an entry, never a text that can be a password.
var ErrConf = &release.Refusal{Code: "bad_odoo_conf", Msg: "SHISO cannot change addons_path in this odoo.conf"}

func confRefused(format string, args ...any) error {
	return fmt.Errorf("%w: %s", ErrConf, fmt.Sprintf(format, args...))
}

// option is one `name = value`, with the lines that go on with it.
type option struct {
	section, name, value string
	// The place of the value in the text: from its first letter to its last, with the comments between its lines.
	start, end int
}

// odooConf is a file as Odoo reads it, which is what Python's RawConfigParser makes of it, and where each value stands.
type odooConf struct {
	text     []byte
	sections []string
	options  []option
}

// parseConf goes through the file line by line as that parser does. It refuses what the parser refuses, and also what
// another version of it, or one with another encoding, would read in another way.
func parseConf(text []byte) (*odooConf, error) {
	if !utf8.Valid(text) {
		return nil, confRefused("it has letters that are not UTF-8")
	}
	c := &odooConf{text: text}
	seen := map[[2]string]bool{} // of a section, the options by name; the section itself by no name
	var open *option             // the option that an indented line goes on with
	var lines []string           // of its value
	closed := func() {
		if open != nil {
			open.value = strings.TrimRight(strings.Join(lines, "\n"), "\n")
			c.options = append(c.options, *open)
		}
		open, lines = nil, nil
	}
	section, indent, at := "", 0, 0
	for i, whole := range strings.SplitAfter(string(text), "\n") {
		begin := at
		at += len(whole)
		line := strings.TrimSuffix(strings.TrimSuffix(whole, "\r\n"), "\n")
		content := strings.Trim(line, " \t")
		comment := content != "" && (content[0] == '#' || content[0] == ';')
		refused := func(why string) (*odooConf, error) { return nil, confRefused("line %d %s", i+1, why) }
		if strings.Contains(line, "\r") || !comment && strings.ContainsFunc(line, unusual) {
			return refused("has a character that is not seen: type the line again")
		}
		if comment {
			continue
		}
		if content == "" {
			lines = append(lines, "")
			continue
		}
		column := strings.Index(line, content)
		to := begin + column + len(content)
		if open != nil && column > indent {
			lines, open.end = append(lines, content), to
			continue
		}
		closed()
		indent = column
		if content[0] == '[' {
			name, rest, whole := strings.Cut(content[1:], "]")
			if !whole || name == "" || strings.Contains(rest, "]") {
				return refused("is not a section that can be read for certain: write it as [name]")
			}
			if seen[[2]string{name}] {
				return refused("begins a section that is there already: write each section once")
			}
			seen[[2]string{name}], section = true, name
			c.sections = append(c.sections, name)
			continue
		}
		sign := strings.IndexAny(content, "=:")
		if section == "" || sign <= 0 {
			return refused("is not an option of a section: write it as name = value, below [options]")
		}
		name := strings.TrimRight(content[:sign], " \t")
		if strings.ContainsFunc(name, func(r rune) bool { return r >= utf8.RuneSelf }) {
			return refused("has an option with a letter that is not one of a to z")
		}
		name = strings.ToLower(name)
		if seen[[2]string{section, name}] {
			return refused("has an option that is there already: write each option once")
		}
		seen[[2]string{section, name}] = true
		value := strings.TrimLeft(content[sign+1:], " \t")
		open, lines = &option{section: section, name: name, start: to - len(value), end: to}, []string{value}
	}
	closed()
	if !slices.Contains(c.sections, "options") {
		return nil, confRefused("it has no [options]")
	}
	return c, nil
}

// unusual: a character that ends a line or counts as a blank for some readers and not for others.
func unusual(r rune) bool {
	return r != ' ' && r != '\t' && (unicode.IsSpace(r) || unicode.IsControl(r))
}

// addons is the option that names Odoo's folders, nil without one.
func (c *odooConf) addons() *option {
	for i, o := range c.options {
		if o.section == "options" && o.name == "addons_path" {
			return &c.options[i]
		}
	}
	return nil
}

// fromTheTop is how a folder begins that does not depend on where Odoo was started: /, ~/, ~user/, $NAME/ or ${NAME}/.
var fromTheTop = regexp.MustCompile(`^(~[A-Za-z0-9_.-]*|\$[A-Za-z_][A-Za-z0-9_]*|\$\{[A-Za-z_][A-Za-z0-9_]*\})?/`)

// folders are the entries of addons_path as they are written there. One that an order cannot name, that Odoo reads from
// the folder it was started in, or that is no folder but the rest of something else, is refused.
func (c *odooConf) folders() ([]string, error) {
	o := c.addons()
	switch {
	case o == nil:
		return nil, confRefused("it has no addons_path in [options]: add the line with all folders that Odoo uses now")
	case slices.Contains([]string{"", "None", "False"}, o.value):
		return nil, confRefused("its addons_path names no folder: write all folders there that Odoo uses now")
	case len(o.value) > maxText:
		return nil, confRefused("its addons_path is too long")
	case strings.Count(o.value, ",") >= maxList:
		return nil, confRefused("its addons_path names more than %d folders", maxList)
	}
	var all []string
	for i, f := range strings.Split(o.value, ",") {
		f = strings.Trim(f, " \t\n")
		refused := func(why string) ([]string, error) {
			return nil, confRefused("entry %d of addons_path %s", i+1, why)
		}
		switch {
		case f == "":
			return refused("is empty: take the comma away")
		case strings.Contains(f, "\n"):
			return refused("goes on in the next line: write a comma between two folders, and other options from the start of a line")
		case strings.ContainsAny(f, "=#;"):
			return refused("has a comment or another option in it, which Odoo reads as part of the folder: write that on a line of its own")
		case !fromTheTop.MatchString(f): // it can be a password on a line of its own, so it is not shown
			return refused("does not begin with /: write the full path")
		case strings.ContainsAny(f, `'"\`):
			// Without the entry: it is a client's, and the reason goes to SHISO.
			return refused("has a quote or a backslash, which cannot be in a deploy: rename the folder")
		case strings.ContainsFunc(f, func(r rune) bool { return !unicode.IsPrint(r) }):
			return refused("has a character that is not seen: type it again")
		}
		all = append(all, f)
	}
	return all, nil
}

// with is the text with these folders in addons_path, and every other byte as before, the comments between the old
// lines too. was and now are the parts that differ. The new text is read again before anybody can write it: every
// other option must be the same.
func (c *odooConf) with(folders []string) (text []byte, was, now string, err error) {
	o := c.addons()
	if o == nil {
		return nil, "", "", confRefused("there is no place for these folders")
	}
	was = string(c.text[o.start:o.end])
	first, rest, _ := strings.Cut(was, "\n")
	now = strings.Join(folders, ",") + first[len(strings.TrimRight(first, " \t\r")):] + "\n"
	for line := range strings.Lines(rest) {
		if t := strings.Trim(line, " \t\r\n"); t == "" || t[0] == '#' || t[0] == ';' {
			now += line
		}
	}
	now = strings.TrimSuffix(strings.TrimSuffix(now, "\n"), "\r")
	text = c.at(o.start, o.end, now)
	again, err := parseConf(text)
	if err != nil {
		return nil, "", "", err
	}
	if got, err := again.folders(); err != nil || !slices.Equal(got, folders) || !c.sameBut(again) {
		return nil, "", "", errors.Join(confRefused("with the new folders it would say something else"), err)
	}
	return text, was, now, nil
}

// back is the text with was in the place of what with wrote; one that has it already stays. Whoever wrote the file since
// then keeps what he wrote. before are the folders of was. others are the lists that this option can have too when nobody
// chose any: over a list that is none of these nothing is written.
func (c *odooConf) back(was, now string, before []string, others ...[]string) ([]byte, error) {
	o := c.addons()
	if o == nil {
		return nil, confRefused("its addons_path is gone")
	}
	if string(c.text[o.start:o.end]) == was {
		return c.text, nil
	}
	folders, err := c.folders()
	if err != nil {
		return nil, err
	}
	if !slices.Equal(before, folders) && !slices.ContainsFunc(others, func(k []string) bool { return slices.Equal(k, folders) }) {
		return nil, confRefused("somebody else changed its addons_path during the deploy")
	}
	end := o.end
	// with left the comments behind the value: they go too, unless somebody wrote on in their last line.
	if rest, same := bytes.CutPrefix(c.text[o.start:], []byte(now)); same && (len(rest) == 0 || rest[0] == '\n' || bytes.HasPrefix(rest, []byte("\r\n"))) {
		end = max(end, o.start+len(now))
	}
	text := c.at(o.start, end, was)
	again, err := parseConf(text)
	if err != nil {
		return nil, err
	}
	if got, err := again.folders(); err != nil || !slices.Equal(got, before) || !c.sameBut(again) {
		return nil, errors.Join(confRefused("with the old folders it would say something else"), err)
	}
	return text, nil
}

func (c *odooConf) at(start, end int, new string) []byte {
	return slices.Concat(c.text[:start], []byte(new), c.text[end:])
}

// sameBut says whether other has the same sections and options, but for the value of addons_path.
func (c *odooConf) sameBut(other *odooConf) bool {
	return slices.Equal(c.sections, other.sections) && slices.EqualFunc(c.options, other.options, func(a, b option) bool {
		return a.section == b.section && a.name == b.name && (a.value == b.value || a.section == "options" && a.name == "addons_path")
	})
}
