//go:build !windows

// SPDX-License-Identifier: MIT
package main

import "os/exec"

func configureChild(_ *exec.Cmd) {}
