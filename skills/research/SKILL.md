---
name: research
description: Research a question from primary sources and write one cited Markdown file. Use when the user asks to research a named question, library, API, protocol, or specification, asks for documentation facts with sources, or invokes `research` directly. Not for questions that the repository code alone answers.
argument-hint: "[<question>]"
metadata:
  credits: mattpocock/skills (MIT)
---

# Research

Answer one question from primary sources and write the result to one Markdown file. If the repository code alone answers the question, do not use this skill; read the code and answer.

## Investigate

1. State the question in one sentence. If the request names no question, ask for it and stop.
2. If the harness offers a fresh background agent, give the reading to it with the question and the source rules below. Otherwise research in this session. If the agent fails or returns no sourced claims, research in this session.
3. Use primary sources only: official documentation, source code, specifications, and first-party APIs. Follow each claim back to the source that owns it. A blog, forum answer, or summary can point to a source; it does not prove a claim.
4. Record for each claim the source URL or file path, and the version or date of the source when it shows one.

## Write

1. Write one English Markdown file: the question, a short answer, then the claims. Cite a source for every claim. Mark each claim without a primary source as unverified.
2. Redact every secret in quoted output. Quote only the lines that carry the signal.
3. If the user names an output path, save to that path. Otherwise save to `docs/research/<slug>.md` and create the directory if it is missing.
4. Make the slug from the question:
   - Lowercase it. Replace each run of characters other than `a-z0-9` with one hyphen. Trim hyphens at both ends.
   - If the slug is longer than 60 characters, cut it at the last hyphen in the first 60 characters. If the first 60 characters hold no hyphen, cut it at exactly 60 characters.
   - If the slug is empty, use `research`.
5. If the file already exists, add `-2`, `-3`, and so on before `.md` until the path is free. Never overwrite a file.
6. Edit no other file.

## Report

Finish with the repository-relative path of the file, the list of verified claims, and the list of unverified claims.
