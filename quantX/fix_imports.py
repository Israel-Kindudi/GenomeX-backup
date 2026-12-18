"""
fix_signal_precedence.py — Find and fix entry/exit overwrite bugs.

Buggy pattern:
    signal[long_entry] = 1
    signal[long_exit] = 2       ← overwrites entry if same bar
    ...

Fixed pattern:
    signal = pd.Series(0, index=df.index, dtype=int)
    signal[long_exit & ~long_entry] = 2
    signal[short_exit & ~short_entry] = -2
    signal[long_entry] = 1
    signal[short_entry] = -1
"""
import re
from pathlib import Path

STRATEGY_DIRS = [
    Path("quant_strategies/strategies"),
]

# Detect the buggy 4-line pattern
BUGGY_PATTERN = re.compile(
    r"(signal\[(?:\w+_)?long_entry\] = SignalType\.LONG_ENTRY\.value\s*\n"
    r"\s*signal\[(?:\w+_)?long_exit\] = SignalType\.LONG_EXIT\.value\s*\n"
    r"\s*signal\[(?:\w+_)?short_entry\] = SignalType\.SHORT_ENTRY\.value\s*\n"
    r"\s*signal\[(?:\w+_)?short_exit\] = SignalType\.SHORT_EXIT\.value)",
    re.MULTILINE,
)


def find_buggy_files():
    """Find all files with the buggy pattern."""
    results = []
    for base in STRATEGY_DIRS:
        if not base.exists():
            continue
        for py_file in base.rglob("*.py"):
            if py_file.name == "__init__.py":
                continue
            text = py_file.read_text(encoding="utf-8")
            if BUGGY_PATTERN.search(text):
                matches = BUGGY_PATTERN.findall(text)
                results.append((py_file, len(matches)))
    return results


def fix_file(py_file: Path, dry_run: bool = False) -> int:
    """
    Fix all buggy patterns in this file.
    Returns count of fixes applied.
    """
    text = py_file.read_text(encoding="utf-8")
    
    def replace_pattern(match):
        # Extract variable names from the match
        matched = match.group(0)
        
        # Extract long_entry, long_exit, short_entry, short_exit variable names
        vars = re.findall(r"signal\[((?:\w+_)?(?:long|short)_(?:entry|exit))\]", matched)
        
        if len(vars) < 4:
            return matched   # can't parse, leave alone
        
        # The 4 variables in order
        long_entry_var = None
        long_exit_var = None
        short_entry_var = None
        short_exit_var = None
        
        for v in vars:
            if 'long_entry' in v:
                long_entry_var = v
            elif 'long_exit' in v:
                long_exit_var = v
            elif 'short_entry' in v:
                short_entry_var = v
            elif 'short_exit' in v:
                short_exit_var = v
        
        if not all([long_entry_var, long_exit_var, short_entry_var, short_exit_var]):
            return matched
        
        # Build the fixed version
        return (
            f"# Fixed: exits first, entries override\n"
            f"        signal[{long_exit_var} & ~{long_entry_var}] = SignalType.LONG_EXIT.value\n"
            f"        signal[{short_exit_var} & ~{short_entry_var}] = SignalType.SHORT_EXIT.value\n"
            f"        signal[{long_entry_var}] = SignalType.LONG_ENTRY.value\n"
            f"        signal[{short_entry_var}] = SignalType.SHORT_ENTRY.value"
        )
    
    new_text, n_replacements = BUGGY_PATTERN.subn(replace_pattern, text)
    
    if n_replacements > 0 and not dry_run:
        py_file.write_text(new_text, encoding="utf-8")
    
    return n_replacements


def main():
    print("Scanning for entry/exit overwrite bugs...")
    buggy = find_buggy_files()
    
    if not buggy:
        print("No buggy patterns found.")
        return
    
    print(f"\nFound {len(buggy)} files with {sum(n for _, n in buggy)} total occurrences:\n")
    
    total_fixes = 0
    for py_file, count in buggy:
        print(f"  {py_file} ({count} occurrences)")
        fixes = fix_file(py_file, dry_run=False)
        total_fixes += fixes
        print(f"    → {fixes} fixes applied")
    
    print(f"\nTotal fixes: {total_fixes}")
    print("\nVerify with:")
    print("  python verify_signals.py")


if __name__ == '__main__':
    main()