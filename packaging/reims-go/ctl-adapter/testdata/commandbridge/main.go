// SPDX-License-Identifier: MIT
// Test-only upstream stand-in: start is translated to command, never executed.
package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"strings"
)

func main() {
	args := append([]string(nil), os.Args[1:]...)
	if len(args) == 0 || args[0] != "show" && args[0] != "start" {
		fmt.Fprintln(os.Stderr, "test bridge refuses any command except show/start-as-command")
		os.Exit(2)
	}
	start := args[0] == "start"
	if start {
		args[0] = "command"
	}
	cmd := exec.Command(os.Getenv("ADAPTER_VERIFY_REAL_CTL"), args...)
	cmd.Stdin, cmd.Stderr = os.Stdin, os.Stderr
	var out bytes.Buffer
	cmd.Stdout = &out
	if err := cmd.Run(); err != nil {
		if exit, ok := err.(*exec.ExitError); ok {
			os.Exit(exit.ExitCode())
		}
		fmt.Fprintln(os.Stderr, "test bridge could not execute isolated real ctl")
		os.Exit(1)
	}
	if !start {
		_, _ = os.Stdout.Write(out.Bytes())
		return
	}
	// Inspect only the printed set -- argument block. Never output the full
	// QEMU command: it contains the SMC key, and it is never executed here.
	script := out.String()
	set, _, ok := strings.Cut(script, "set -- ")
	_ = set
	if !ok {
		fmt.Fprintln(os.Stderr, "test bridge found no set argument block")
		os.Exit(1)
	}
	_, block, _ := strings.Cut(script, "set -- ")
	lines := strings.Split(block, "\n")
	var flags []string
	for _, line := range lines[1:] {
		if !strings.HasPrefix(line, "  ") {
			break
		}
		flags = append(flags, strings.TrimSpace(line))
	}
	var qmpFlags []string
	for _, line := range flags {
		if strings.HasPrefix(line, "-qmp ") {
			qmpFlags = append(qmpFlags, line)
		}
	}
	joined := strings.Join(flags, "\n")
	joined = strings.ReplaceAll(joined, `\\`, `\`)
	joined = strings.ReplaceAll(joined, "'\"'\"'", "'")
	joined = strings.ReplaceAll(joined, "'\\''", "'")
	wanted := "unix:" + strings.ReplaceAll(os.Getenv("ADAPTER_VERIFY_VM_DIR"), ",", ",,") + `\qmp.sock,server=on,wait=off`
	_ = json.NewEncoder(os.Stdout).Encode(map[string]any{
		"real_upstream_parser_passed":     true,
		"qmp_endpoints_in_argument_block": len(qmpFlags),
		"qmp_arguments":                   qmpFlags,
		"legacy_endpoint_preserved":       strings.Contains(joined, wanted),
		"saved_arguments_preserved":       strings.Contains(joined, "saved-qmp-probe"),
		"temporary_arguments_preserved":   strings.Contains(joined, "temporary-qmp-probe"),
		"qemu_command_executed":           false,
	})
}
