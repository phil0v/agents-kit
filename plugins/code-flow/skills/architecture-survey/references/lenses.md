# Survey lenses and candidate card

Each lens applies the `<package>/standards/code-design.md` rules that it names. A lens adds no term of its own: use the words of those rules.

## Lenses

```text
shallow module: DESIGN-SIMPLICITY-11, DESIGN-ARCHITECTURE-6
deletion test: DESIGN-SIMPLICITY-8, DESIGN-SIMPLICITY-11
locality: DESIGN-ARCHITECTURE-5, DESIGN-ARCHITECTURE-7, DESIGN-ISOLATION-3, DESIGN-SMELLS-5
leak across a seam: DESIGN-ISOLATION-2, DESIGN-ERRORS-4, DESIGN-SMELLS-6
untestable through its interface: DESIGN-ARCHITECTURE-14, DESIGN-ISOLATION-7
```

A lens applies with file evidence when a file in the scope breaks one of its rules and the candidate cites it. The citation names the file and the lines. A lens applies by inference when no cited file shows the break.

## Candidate card

```markdown
### <rank>. <candidate title>

- Strength: Strong | Worth exploring | Speculative
- Lenses: <lens names>
- Files: <repository paths>
- Problem: <the rules each file breaks, with the evidence>
- Solution: <the change, in rule words; no interface>
- Benefits: locality: <effect>; tests: <effect>
- ADR conflict: none | <ADR path and the decision the solution re-opens>
```

- `Strong`: two or more lenses apply, each with file evidence.
- `Worth exploring`: one lens applies with file evidence.
- `Speculative`: a lens applies by inference, with no file evidence.
