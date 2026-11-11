// SPDX-License-Identifier: GPL-3.0-only
package main

import (
    "os"
    "os/exec"
    "strings"
    "testing"
)

func TestLauncherProcess(t *testing.T) {
    if os.Getenv("ROKORAG_LAUNCHER_TEST") != "1" { return }
    os.Args = append([]string{"launcher"}, strings.Split(os.Getenv("ROKORAG_TEST_ARGS"), "\n")...)
    main()
}

func TestLauncher(t *testing.T) {
    for _, test := range []struct{name, mapping, command, expected string; fails bool}{
        {"environment and exec", `{"EXAMPLE":"literal"}`, "/bin/sh\n-c\ntest \"$EXAMPLE\" = literal && test -z \"$ROKORAG_SECRET_ENV\"", "", false},
        {"malformed mapping", `{`, "/bin/true", "invalid secret environment mapping", true},
        {"missing secret", `{"EXAMPLE":"@@SECRET:ROKORAG_MISSING_TEST_SECRET@@"}`, "/bin/true", "cannot read required secret", true},
        {"missing executable", `{}`, "/missing-rokorag-test-command", "application executable not found", true},
    } {
        t.Run(test.name, func(t *testing.T) {
            command := exec.Command(os.Args[0], "-test.run=^TestLauncherProcess$")
            command.Env = append(os.Environ(), "ROKORAG_LAUNCHER_TEST=1", "ROKORAG_SECRET_ENV="+test.mapping, "ROKORAG_TEST_ARGS="+test.command)
            output, err := command.CombinedOutput()
            if (err != nil) != test.fails || !strings.Contains(string(output), test.expected) {
                t.Fatalf("unexpected exit/output: %v %s", err, output)
            }
        })
    }
}
