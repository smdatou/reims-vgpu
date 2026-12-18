// SPDX-License-Identifier: MIT
package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"strconv"
	"strings"
	"testing"
)

type observed struct {
	Args  []string `json:"args"`
	Input string   `json:"input"`
	CWD   string   `json:"cwd"`
	Env   string   `json:"env"`
}

// A copied test executable provides a real child process without QEMU or a VM.
func TestMain(m *testing.M) {
	if os.Getenv("ADAPTER_TEST_FAKE_UPSTREAM") == "1" && filepath.Base(os.Args[0]) == upstreamName {
		args := os.Args[1:]
		if len(args) > 0 && args[0] == "show" {
			if os.Getenv("ADAPTER_TEST_SHOW_FAIL") != "" {
				fmt.Fprintln(os.Stderr, "fake-show-failure")
				os.Exit(19)
			}
			fmt.Printf("  directory     %s\n", os.Getenv("ADAPTER_TEST_VM_DIR"))
			if saved := os.Getenv("ADAPTER_TEST_SAVED_EXTRA"); saved != "" {
				fmt.Printf("  extra args    %s\n", saved)
			}
			os.Exit(0)
		}
		in, _ := io.ReadAll(os.Stdin)
		cwd, _ := os.Getwd()
		_ = json.NewEncoder(os.Stdout).Encode(observed{args, string(in), cwd, os.Getenv("ADAPTER_TEST_PRESERVE")})
		fmt.Fprintln(os.Stderr, "fake-stderr")
		code, _ := strconv.Atoi(os.Getenv("ADAPTER_TEST_EXIT"))
		os.Exit(code)
	}
	os.Exit(m.Run())
}

func fakeUpstream(t *testing.T) string {
	t.Helper()
	t.Setenv("ADAPTER_TEST_FAKE_UPSTREAM", "1")
	t.Setenv("ADAPTER_TEST_PRESERVE", "space ' quote \\ $ & Unicode-测试")
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(exe)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), upstreamName)
	if err := os.WriteFile(path, data, 0755); err != nil {
		t.Fatal(err)
	}
	return path
}

func invokeFake(t *testing.T, upstream string, args []string) (observed, int, string) {
	t.Helper()
	var out, stderr bytes.Buffer
	code := run(upstream, args, strings.NewReader("caller stdin\n"), &out, &stderr)
	var got observed
	if out.Len() > 0 {
		if err := json.Unmarshal(out.Bytes(), &got); err != nil {
			t.Fatal(err)
		}
	}
	return got, code, stderr.String()
}

func TestPassthroughKeepsArgumentsStreamsEnvironmentCWDAndExitCode(t *testing.T) {
	upstream := fakeUpstream(t)
	t.Setenv("ADAPTER_TEST_EXIT", "37")
	args := []string{"set", "VM with spaces", "--extra-args", `-drive 'file=E:\a b\c.qcow2,id=extra'`, "--env=KEY=a'b"}
	got, code, stderr := invokeFake(t, upstream, args)
	cwd, _ := os.Getwd()
	if !reflect.DeepEqual(got.Args, args) || got.Input != "caller stdin\n" || got.Env != os.Getenv("ADAPTER_TEST_PRESERVE") || got.CWD != cwd || code != 37 || stderr != "fake-stderr\n" {
		t.Fatalf("passthrough changed data: code=%d stderr=%q observation=%+v", code, stderr, got)
	}
}

func TestStartAddsOnlyOneTemporaryEndpointAndPreservesAllOriginalArguments(t *testing.T) {
	upstream := fakeUpstream(t)
	dir := `E:\adapter-test\VM 'quoted, space 测试`
	t.Setenv("ADAPTER_TEST_VM_DIR", dir)
	t.Setenv("ADAPTER_TEST_SAVED_EXTRA", `-smbios type=17 -device 'usb-storage,id=saved'`)
	for _, inline := range []bool{false, true} {
		t.Run(strconv.FormatBool(inline), func(t *testing.T) {
			extra := `-drive 'file=E:\a b\c.qcow2,id=extra' -name 'caller choice' # keep this comment`
			args := []string{"start", "--env", "X=--", "--headless", "VM name", "--env=Y=quote'"}
			index := len(args) + 1
			if inline {
				args = append(args, "--extra-args="+extra)
				index--
			} else {
				args = append(args, "--extra-args", extra)
			}
			got, code, stderr := invokeFake(t, upstream, args)
			if code != 0 || stderr != "fake-stderr\n" {
				t.Fatalf("code=%d stderr=%q", code, stderr)
			}
			if len(got.Args) != len(args) {
				t.Fatal("argument count changed")
			}
			for i, arg := range args {
				if i != index && got.Args[i] != arg {
					t.Fatalf("original argument %d changed", i)
				}
			}
			value := strings.TrimPrefix(got.Args[index], "--extra-args=")
			if !strings.HasPrefix(value, extra+"\n") {
				t.Fatal("original temporary argument string was rewritten")
			}
			words, err := shellWords(value)
			if err != nil || len(words) != 6 || words[4] != "-qmp" {
				t.Fatalf("appended endpoint is not a separate word: %v %#v", err, words)
			}
			fields := qemuFields(words[5])
			if fields[0] != "unix:"+filepath.Join(dir, "qmp.sock") {
				t.Fatal("path was not preserved through both quoting layers")
			}
		})
	}
}

func TestStartDelimiterAndOptionValuesAreNotConfused(t *testing.T) {
	upstream := fakeUpstream(t)
	t.Setenv("ADAPTER_TEST_VM_DIR", t.TempDir())
	args := []string{"start", "--env", "--", "--", "VM name"}
	got, code, _ := invokeFake(t, upstream, args)
	if code != 0 || len(got.Args) != len(args)+2 || got.Args[2] != "--" || got.Args[3] != "--extra-args" || got.Args[5] != "--" || got.Args[6] != "VM name" {
		t.Fatalf("delimiter handling: code=%d %#v", code, got.Args)
	}
	got, code, _ = invokeFake(t, upstream, []string{"start", "--help"})
	if code != 0 || !reflect.DeepEqual(got.Args, []string{"start", "--help"}) {
		t.Fatal("help was not passed through")
	}
}

func TestExistingSavedOrTemporaryLegacyEndpointIsNotDuplicated(t *testing.T) {
	upstream := fakeUpstream(t)
	dir := t.TempDir()
	t.Setenv("ADAPTER_TEST_VM_DIR", dir)
	endpoint := "-qmp " + shellQuote("unix:"+filepath.Join(dir, "qmp.sock")+",server=on,wait=off")
	for _, saved := range []bool{true, false} {
		t.Run(strconv.FormatBool(saved), func(t *testing.T) {
			args := []string{"start", "macos"}
			if saved {
				t.Setenv("ADAPTER_TEST_SAVED_EXTRA", endpoint)
			} else {
				args = append(args, "--extra-args", endpoint)
			}
			got, code, _ := invokeFake(t, upstream, args)
			if code != 0 || !reflect.DeepEqual(got.Args, args) {
				t.Fatalf("already present endpoint changed: code=%d %#v", code, got.Args)
			}
		})
	}
}

func TestFailureNeverStartsAndDoesNotPrintCapturedConfiguration(t *testing.T) {
	upstream := fakeUpstream(t)
	t.Setenv("ADAPTER_TEST_VM_DIR", "relative-dir")
	t.Setenv("ADAPTER_TEST_SAVED_EXTRA", "sensitive-test-marker")
	got, code, stderr := invokeFake(t, upstream, []string{"start", "macos"})
	if code != 2 || got.Args != nil || strings.Contains(stderr, "sensitive-test-marker") {
		t.Fatal("invalid directory reached start or leaked the captured show output")
	}
	t.Setenv("ADAPTER_TEST_SHOW_FAIL", "1")
	_, code, stderr = invokeFake(t, upstream, []string{"start", "macos"})
	if code != 19 || stderr != "fake-show-failure\n" {
		t.Fatal("show failure exit code/diagnostic changed")
	}
}

func TestRejectsMalformedAndConflictingInputs(t *testing.T) {
	for _, args := range [][]string{{}, {"--env"}, {"macos", "other"}, {"--extra-args=a", "--extra-args=b", "macos"}, {"--unknown", "macos"}} {
		if _, err := parseStart(args); err == nil {
			t.Fatalf("invalid start accepted: %#v", args)
		}
	}
	for _, value := range []string{`-name "unterminated`, `-name E:\unquoted`} {
		if _, err := shellWords(value); err == nil {
			t.Fatal("unsafe shell string accepted")
		}
	}
	req, _ := parseStart([]string{"macos"})
	if _, err := addLegacyQMP([]string{"start", "macos"}, req, `E:\`+strings.Repeat("x", 110)); err == nil {
		t.Fatal("oversized socket path accepted")
	}
	_, err := existingLegacyQMP([]string{"start", "macos"}, req, "extra args  -qmp 'unix:E:\\VM\\qmp.sock,server=off'", `E:\VM`)
	if err == nil {
		t.Fatal("conflicting endpoint accepted")
	}
}

func TestShowDirectoryExpansionAndQuoting(t *testing.T) {
	t.Setenv("USERPROFILE", `C:\Users\Test User`)
	got, err := showDirectory("name\n  directory     ~\\VM 'quoted'\n  extra args    ignored\n")
	if err != nil || got != `C:\Users\Test User\VM 'quoted'` {
		t.Fatalf("expanded directory=%q err=%v", got, err)
	}
	for _, value := range []string{"", "plain", "a b", "a'b", `E:\backslash\quote' and ,comma`, "测试"} {
		got, err := shellWords(shellQuote(value))
		if err != nil || len(got) != 1 || got[0] != value {
			t.Fatalf("quote round trip failed for %q", value)
		}
	}
}

func TestSavedShowEscapesAreDecodedWithoutRelaxingTemporaryArgumentRules(t *testing.T) {
	req, _ := parseStart([]string{"macos"})
	show := `extra args    -qmp "unix:E:\\VM path\\qmp.sock,server=on,wait=off"`
	present, err := existingLegacyQMP([]string{"start", "macos"}, req, show, `E:\VM path`)
	if err != nil || !present {
		t.Fatalf("show's POSIX escaping was not decoded: present=%v err=%v", present, err)
	}
	if _, err := shellWords(`-qmp "unix:E:\\VM path\\qmp.sock,server=on,wait=off"`); err == nil {
		t.Fatal("temporary arguments accepted the backslashes upstream refuses")
	}
}
