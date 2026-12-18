// SPDX-License-Identifier: MIT
// This frontend adds a legacy QMP endpoint to an upstream reims-ctl start.
package main

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

const upstreamName = "reims-ctl-upstream.exe"

type startRequest struct {
	name       string
	extraIndex int // index of the existing value, or the --extra-args=... argument
	inline     bool
	help       bool
	delimiter  int
}

func main() {
	exe, err := os.Executable()
	if err != nil {
		fmt.Fprintln(os.Stderr, "reims-ctl adapter: cannot locate this executable")
		os.Exit(1)
	}
	upstream := filepath.Join(filepath.Dir(exe), upstreamName)
	os.Exit(run(upstream, os.Args[1:], os.Stdin, os.Stdout, os.Stderr))
}

func run(upstream string, args []string, stdin io.Reader, stdout, stderr io.Writer) int {
	if len(args) == 0 || args[0] != "start" {
		return invoke(upstream, args, stdin, stdout, stderr)
	}
	req, err := parseStart(args[1:])
	if err != nil {
		// A future start option is not silently accepted without adaptation.
		fmt.Fprintln(stderr, "reims-ctl adapter: unsupported or invalid start arguments; no VM was started")
		return 2
	}
	if req.help {
		return invoke(upstream, args, stdin, stdout, stderr)
	}
	var show bytes.Buffer
	code := invoke(upstream, []string{"show", req.name}, nil, &show, stderr)
	if code != 0 {
		return code
	}
	dir, err := showDirectory(show.String())
	if err != nil {
		// Never print the captured show output or the original command arguments.
		fmt.Fprintln(stderr, "reims-ctl adapter: cannot safely resolve the VM directory from upstream show; no VM was started")
		return 2
	}
	present, err := existingLegacyQMP(args, req, show.String(), dir)
	if err != nil {
		fmt.Fprintln(stderr, "reims-ctl adapter: cannot safely inspect existing QMP arguments; no VM was started")
		return 2
	}
	if present {
		return invoke(upstream, args, stdin, stdout, stderr)
	}
	adapted, err := addLegacyQMP(args, req, dir)
	if err != nil {
		fmt.Fprintln(stderr, "reims-ctl adapter: cannot construct the legacy QMP endpoint; no VM was started")
		return 2
	}
	return invoke(upstream, adapted, stdin, stdout, stderr)
}

// parseStart recognizes the options of upstream 85d71eb. Values of --env and
// --extra-args are opaque: a value containing --help or a VM name stays a value.
func parseStart(args []string) (startRequest, error) {
	r := startRequest{extraIndex: -1, delimiter: -1}
	positional := false
	for i := 0; i < len(args); i++ {
		a := args[i]
		if !positional {
			switch {
			case a == "--":
				r.delimiter = i + 1
				positional = true
				continue
			case a == "--help" || a == "-h":
				r.help = true
				continue
			case a == "--headless":
				continue
			case a == "--extra-args" || a == "--env":
				if i+1 == len(args) {
					return r, errors.New("missing option value")
				}
				i++
				if a == "--extra-args" {
					if r.extraIndex >= 0 {
						return r, errors.New("repeated extra arguments")
					}
					r.extraIndex = i + 1 // account for the leading start
				}
				continue
			case strings.HasPrefix(a, "--extra-args="):
				if r.extraIndex >= 0 {
					return r, errors.New("repeated extra arguments")
				}
				r.extraIndex, r.inline = i+1, true
				continue
			case strings.HasPrefix(a, "--env="):
				continue
			case strings.HasPrefix(a, "-"):
				return r, errors.New("unknown option")
			}
		}
		if r.name != "" || a == "" {
			return r, errors.New("invalid VM name arguments")
		}
		r.name = a
	}
	if r.name == "" && !r.help {
		return r, errors.New("missing VM name")
	}
	return r, nil
}

func showDirectory(text string) (string, error) {
	var dir string
	scanner := bufio.NewScanner(strings.NewReader(text))
	scanner.Buffer(make([]byte, 4096), 4<<20)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if !strings.HasPrefix(line, "directory") || len(line) == len("directory") {
			continue
		}
		if c := line[len("directory")]; c != ' ' && c != '\t' {
			continue
		}
		value := strings.TrimSpace(line[len("directory"):])
		if value == "" || (dir != "" && dir != value) {
			return "", errors.New("ambiguous directory")
		}
		dir = value
	}
	if err := scanner.Err(); err != nil {
		return "", err
	}
	if dir == "~" || strings.HasPrefix(dir, "~\\") || strings.HasPrefix(dir, "~/") {
		home := os.Getenv("USERPROFILE") // upstream paths::home on Windows
		if home == "" {
			return "", errors.New("missing user profile")
		}
		dir = filepath.Join(home, strings.TrimLeft(strings.TrimPrefix(dir, "~"), "/\\"))
	}
	if !filepath.IsAbs(dir) || strings.ContainsAny(dir, "\x00\r\n") {
		return "", errors.New("directory is not an absolute path")
	}
	return dir, nil
}

func addLegacyQMP(args []string, req startRequest, dir string) ([]string, error) {
	socket := filepath.Join(dir, "qmp.sock")
	// QEMU's option-list grammar doubles a comma in a path. Upstream's shell
	// grammar preserves backslashes only inside single quotes.
	if len(socket) > 107 || strings.ContainsAny(socket, "\x00\r\n") {
		return nil, errors.New("legacy socket path exceeds the Windows AF_UNIX limit")
	}
	endpoint := "unix:" + strings.ReplaceAll(socket, ",", ",,") + ",server=on,wait=off"
	addition := "-qmp " + shellQuote(endpoint)
	out := append([]string(nil), args...)
	if req.extraIndex < 0 {
		// An option after a positional -- would be a positional value, so insert
		// the new option before the delimiter instead.
		at := len(out)
		if req.delimiter >= 0 {
			at = req.delimiter
		}
		out = append(out, "", "")
		copy(out[at+2:], out[at:len(out)-2])
		out[at], out[at+1] = "--extra-args", addition
		return out, nil
	}
	old := out[req.extraIndex]
	if req.inline {
		old = strings.TrimPrefix(old, "--extra-args=")
	}
	// Do not parse/requote/reorder a caller's existing temporary arguments.
	if old != "" {
		// A newline also terminates a trailing shell comment in the old text.
		addition = old + "\n" + addition
	}
	if req.inline {
		addition = "--extra-args=" + addition
	}
	out[req.extraIndex] = addition
	return out, nil
}

// show quotes the saved argument vector using qemu::quote. Temporary arguments
// are kept exactly as supplied; tokenization here is solely for duplicate-bind
// detection, never to rewrite either argument list.
func existingLegacyQMP(args []string, req startRequest, show, dir string) (bool, error) {
	type quotedText struct {
		text  string
		posix bool // show uses qemu::quote, including quoted escaped backslashes
	}
	var texts []quotedText
	for _, line := range strings.Split(show, "\n") {
		line = strings.TrimSpace(line)
		if strings.HasPrefix(line, "extra args") && len(line) > len("extra args") {
			if c := line[len("extra args")]; c == ' ' || c == '\t' {
				texts = append(texts, quotedText{strings.TrimSpace(line[len("extra args"):]), true})
			}
		}
	}
	if req.extraIndex >= 0 {
		text := args[req.extraIndex]
		if req.inline {
			text = strings.TrimPrefix(text, "--extra-args=")
		}
		texts = append(texts, quotedText{text, false})
	}
	wanted := filepath.Join(dir, "qmp.sock")
	found := false
	for _, text := range texts {
		words, err := splitWords(text.text, text.posix)
		if err != nil {
			return false, err
		}
		for i := 0; i < len(words); i++ {
			word := words[i]
			var endpoint string
			if word == "-qmp" || word == "--qmp" {
				i++
				if i == len(words) {
					return false, errors.New("missing QMP endpoint")
				}
				endpoint = words[i]
			} else if strings.HasPrefix(word, "-qmp=") {
				endpoint = strings.TrimPrefix(word, "-qmp=")
			} else if strings.HasPrefix(word, "--qmp=") {
				endpoint = strings.TrimPrefix(word, "--qmp=")
			}
			fields := qemuFields(endpoint)
			if len(fields) == 0 || !strings.HasPrefix(fields[0], "unix:") {
				continue
			}
			path := strings.TrimPrefix(fields[0], "unix:")
			if !filepath.IsAbs(path) {
				path = filepath.Join(dir, path) // upstream starts QEMU in the VM directory
			}
			if !strings.EqualFold(filepath.Clean(path), filepath.Clean(wanted)) {
				continue
			}
			server := false
			for _, field := range fields[1:] {
				server = server || field == "server" || field == "server=on" || field == "server=yes" || field == "server=true"
			}
			if !server || found {
				return false, errors.New("legacy endpoint is not a unique server")
			}
			found = true
		}
	}
	return found, nil
}

func qemuFields(s string) []string {
	const marker = "\x00"
	parts := strings.Split(strings.ReplaceAll(s, ",,", marker), ",")
	for i := range parts {
		parts[i] = strings.ReplaceAll(parts[i], marker, ",")
	}
	return parts
}

// shellWords implements the quoting accepted by upstream vm::split_args:
// shell words, quotes, # comments at word boundaries; no unquoted backslashes.
// Saved show output also uses this grammar. It performs no expansion.
func shellWords(text string) ([]string, error) {
	return splitWords(text, false)
}

func splitWords(text string, posix bool) ([]string, error) {
	var words []string
	var word strings.Builder
	var quote byte
	started := false
	flush := func() {
		if started {
			words = append(words, word.String())
			word.Reset()
			started = false
		}
	}
	for i := 0; i < len(text); i++ {
		c := text[i]
		if quote == '\'' {
			if c == '\'' {
				quote = 0
			} else {
				word.WriteByte(c)
			}
			continue
		}
		if c == '\\' {
			if !posix || i+1 == len(text) {
				return nil, errors.New("backslash outside single quotes")
			}
			next := text[i+1]
			if quote == 0 || strings.ContainsRune("\"\\$`\n", rune(next)) {
				i++
				if next != '\n' {
					word.WriteByte(next)
					started = true
				}
				continue
			}
			// Inside double quotes, POSIX preserves a backslash before an
			// ordinary character. This branch is for show output only.
			word.WriteByte(c)
			continue
		}
		if quote == '"' {
			if c == '"' {
				quote = 0
			} else {
				word.WriteByte(c)
			}
			continue
		}
		if c == '\'' || c == '"' {
			quote, started = c, true
			continue
		}
		if c == '#' && !started {
			for i < len(text) && text[i] != '\n' {
				i++
			}
			continue
		}
		if strings.ContainsRune(" \t\r\n", rune(c)) {
			flush()
			continue
		}
		word.WriteByte(c)
		started = true
	}
	if quote != 0 {
		return nil, errors.New("unbalanced quotes")
	}
	flush()
	return words, nil
}

func shellQuote(s string) string {
	return "'" + strings.ReplaceAll(s, "'", "'\"'\"'") + "'"
}

func invoke(upstream string, args []string, stdin io.Reader, stdout, stderr io.Writer) int {
	cmd := exec.Command(upstream, args...)
	configureChild(cmd)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = stdin, stdout, stderr
	// Env=nil and Dir="" preserve the caller's complete environment and cwd.
	if err := cmd.Run(); err != nil {
		var exit *exec.ExitError
		if errors.As(err, &exit) {
			return exit.ExitCode()
		}
		fmt.Fprintln(stderr, "reims-ctl adapter: could not execute the bundled upstream executable")
		return 1
	}
	return 0
}
