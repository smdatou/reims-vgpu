//go:build windows

// SPDX-License-Identifier: MIT
package main

import (
	"os/exec"
	"syscall"
)

func configureChild(cmd *exec.Cmd) {
	window, _, _ := syscall.NewLazyDLL("kernel32.dll").NewProc("GetConsoleWindow").Call()
	if window == 0 {
		// Match Reims-Go's hidden-console invocation when there is no caller's
		// console to inherit. A caller with a console keeps normal TUI behavior.
		cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	}
}
