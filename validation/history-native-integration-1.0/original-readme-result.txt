F                                                                        [100%]
=================================== FAILURES ===================================
___________ test_readme_bash_commands_are_well_formed_and_resolvable ___________

    def test_readme_bash_commands_are_well_formed_and_resolvable():
        text = README.read_text(encoding="utf-8")
        commands = _extract_bash_commands(text)
    
        assert commands, "No bash commands found in README"
    
        cli_choices = _cli_choices()
    
        # Keep this in sync with run_model() accepted values in llmstack/cli.py.
        model_subcommands = {"list", "use", "recommend", "preset", "help", "-h", "--help"}
    
        for cmd in commands:
            if cmd.startswith("bash bin/"):
                script = cmd.split()[1]
                script_path = ROOT / script
                assert script_path.exists(), f"README references missing script: {script}"
                assert script_path.is_file(), f"README script target is not a file: {script}"
    
                # Syntax-only check to avoid starting long-running services.
                subprocess.run(["bash", "-n", str(script_path)], check=True, cwd=ROOT)
                continue
    
            if cmd.startswith("source env/bin/activate"):
                assert (ROOT / "env" / "bin" / "activate").exists(), "env/bin/activate not found"
                continue
    
            if cmd.startswith("env/bin/python -m llmstack.cli "):
                parts = cmd.split()
                assert len(parts) >= 4, f"Malformed llmstack CLI command: {cmd}"
                subcmd = parts[3]
                assert subcmd in cli_choices, f"Unknown llmstack CLI command in README: {subcmd}"
                if subcmd == "model" and len(parts) >= 5:
                    model_sub = parts[4]
                    assert model_sub in model_subcommands, (
                        f"Unknown llmstack model subcommand in README: {model_sub}"
                    )
                continue
    
            if cmd.startswith("python -m llmstack.cli "):
                parts = cmd.split()
                assert len(parts) >= 4, f"Malformed llmstack CLI command: {cmd}"
                subcmd = parts[3]
                assert subcmd in cli_choices, f"Unknown llmstack CLI command in README: {subcmd}"
                if subcmd == "model" and len(parts) >= 5:
                    model_sub = parts[4]
                    assert model_sub in model_subcommands, (
                        f"Unknown llmstack model subcommand in README: {model_sub}"
                    )
                continue
    
            if cmd.startswith("python3 -m llmstack.tools."):
                mod = cmd.split()[2]
                assert mod.startswith("llmstack.tools."), f"Unexpected tools module format: {cmd}"
                rel = mod.replace(".", "/") + ".py"
                assert (ROOT / rel).exists(), f"Missing module referenced in README: {mod}"
                continue
    
            if cmd.startswith("cat >") or cmd.startswith("env/bin/python - <<"):
                # Heredoc starters are validated structurally by parser; runtime effects are context-specific.
                continue
    
            if cmd.startswith("cd ") or cmd.startswith("mkdir ") or cmd.startswith("git init"):
                continue
    
            # Keep this explicit: any new command pattern in README must be reviewed.
>           raise AssertionError(f"Unclassified README command pattern: {cmd}")
E           AssertionError: Unclassified README command pattern: ```

tests/test_readme_commands.py:131: AssertionError
=========================== short test summary info ============================
FAILED tests/test_readme_commands.py::test_readme_bash_commands_are_well_formed_and_resolvable - AssertionError: Unclassified README command pattern: ```
1 failed in 0.07s
