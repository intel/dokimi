# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Extract commit-pinned evidence and draft product discovery scenarios."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
from collections import Counter
from collections.abc import Callable, Mapping
from itertools import zip_longest
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

from dokimi import process
from dokimi.digest_entries import listed_entries
from dokimi.llm import ChatModel
from dokimi.llm_json import extract_json_array
from dokimi.repos.code_index.symbols import is_local

if TYPE_CHECKING:
    from dokimi.repos.code_index import CodeIndex
    from dokimi.scorecard.web import WebAnswer

_EXAMPLE = re.compile(r':ref:`(cpp|dpc)_([\w.-]+\.cpp)`')
_OVERVIEWS = {'readme', 'overview', 'index', 'quickstart', 'getting-started'}
_DOCUMENT_SUFFIXES = {'.md', '.rst', '.txt', '.yaml', '.yml', '.json'}
_LINK = re.compile(r'\[[^\]\n]+\]\(([^)\s]+)\)')
_DIRECTIVE = re.compile(r'^\s*\.\. (include|literalinclude)::\s+(\S+)')


def _git(repo: Path, *args: str) -> str:
    result = process.git(*args, cwd=repo)
    if result.returncode:
        raise ValueError(process.git_failure(result))
    return result.stdout


def _priority(path: str) -> int:
    name = PurePosixPath(path).stem.lower()
    if name in {'readme', 'install', 'installation', 'quickstart', 'getting-started',
                'algorithms', 'patching', 'usage', 'verbose'}:
        return 0
    return 1 if path.startswith(('doc/', 'docs/')) else 2


def source_identity(data: dict[str, Any]) -> dict[str, str]:
    return {key: data[key] for key in ('commit', 'snapshot') if key in data}


def _excerpt(path: str, lines: list[str], start: int = 1) -> dict[str, Any]:
    return dict(path=path, start_line=start, end_line=start + len(lines) - 1,
                text='\n'.join(line[:240] for line in lines))


def _links(path: str, lines: list[str], paths: set[str]) -> list[dict[str, Any]]:
    links = []
    for number, line in enumerate(lines, 1):
        for raw in _LINK.findall(line):
            try:
                ref = urlsplit(raw)
            except ValueError:
                continue
            if ref.scheme or ref.netloc or not ref.path:
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(ref.path)))
            if target in paths and target != path:
                links.append(dict(path=path, line=number, kind='link', target=target))
    return links


def collect_documents(root: Path, max_files: int, context: str, *, max_lines: int = 160) -> dict[str, Any]:
    """Capture a stable local snapshot of product documentation, without repository access."""
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError('--documents must be a directory')
    files = sorted(path for path in listed_entries(root) if not path.is_symlink() and path.is_file()
                   and path.suffix.lower() in _DOCUMENT_SUFFIXES)
    documents = {}
    for path in files:
        if path.stat().st_size > 2_000_000:
            raise ValueError(f'Document exceeds 2 MB. Split into excerpts: {path.relative_to(root)}')
        documents[path.relative_to(root).as_posix()] = path.read_text(encoding='utf-8')
    snapshot = hashlib.sha256(json.dumps(documents, sort_keys=True).encode('utf-8', errors='surrogatepass')).hexdigest()
    order = sorted(documents, key=lambda path: (_priority(path), path))
    if context == 'overview':
        order = [path for path in order if PurePosixPath(path).stem.lower() in _OVERVIEWS]
        order.sort(key=lambda path: '/' in path)
        max_files = 1
    evidence = []
    edges = []
    for name in order:
        lines = documents[name].splitlines()[:max_lines]
        if not any(line.strip() for line in lines):
            continue
        evidence.append(_excerpt(name, lines))
        if context == 'graph':
            edges.extend(_links(name, lines, set(documents)))
        if len(evidence) >= max_files:
            break
    return dict(snapshot=snapshot, evidence=evidence, edges=edges)


def _repo_candidates(paths: set[str], context: str) -> list[str]:
    groups: list[list[str]] = [[], [], []]
    for path in sorted(paths):
        file = PurePosixPath(path)
        if file.stem.lower() in {'agents', 'contributing', 'maintainers', 'license', 'code-of-conduct'}:
            continue
        if file.suffix.lower() not in {'.md', '.rst', '.py', '.cpp', '.hpp'}:
            continue
        if path.startswith(('doc/', 'docs/', 'examples/', 'samples/')) or '/' not in path:
            groups[_priority(path)].append(path)
    groups[1].sort(key=lambda path: ('/api/' not in path, path))
    groups[2].sort(key=lambda path: (not path.startswith(('examples/', 'samples/')), path))
    # Keep general orientation first, then give examples and detailed docs comparable room.
    candidates = groups[0] + [path for pair in zip_longest(groups[1], groups[2])
                              for path in pair if path is not None]
    if context == 'overview':
        candidates = [path for path in candidates if PurePosixPath(path).stem.lower() == 'readme'
                      and '/' not in path][:1]
    return candidates


def _repo_graph_edges(path: str, lines: list[str], paths: set[str],
                      example_refs: dict[tuple[str, str], list[str]]) -> list[dict[str, Any]]:
    edges = _links(path, lines, paths)
    for number, line in enumerate(lines, 1):
        match = _DIRECTIVE.match(line)
        if match:
            kind, ref = match.groups()
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), ref))
            if target in paths:
                edges.append(dict(path=path, line=number, kind=kind, target=target))
        for ref in _EXAMPLE.findall(line):
            matches = example_refs.get(ref, [])
            if len(matches) == 1:
                edges.append(dict(path=path, line=number, kind='example', target=matches[0]))
    return edges


def collect(repo: Path, revision: str, max_files: int, context: str = 'graph',
            index: CodeIndex | None = None, *, max_lines: int = 160) -> dict[str, Any]:
    sha = _git(repo, 'rev-parse', '--verify', '--end-of-options', f'{revision}^{{commit}}').strip()
    entries = _git(repo, 'ls-tree', '-r', '-z', sha).split('\0')
    paths: set[str] = set()
    for entry in entries:
        metadata, _, path = entry.partition('\t')
        if metadata.startswith(('100644 blob ', '100755 blob ')):
            paths.add(path)
    candidates = _repo_candidates(paths, context)
    example_refs: dict[tuple[str, str], list[str]] = {}
    for path in sorted(paths):
        parts = PurePosixPath(path).parts
        if parts[:2] == ('examples', 'oneapi') and len(parts) > 3:
            example_refs.setdefault((parts[2], parts[-1]), []).append(path)
    evidence = []
    edges = []
    for path in candidates[:max_files]:
        lines = _git(repo, 'show', f'{sha}:{path}').splitlines()[:max_lines]
        if not any(line.strip() for line in lines):
            continue
        evidence.append(_excerpt(path, lines))
        if context == 'graph':
            edges.extend(_repo_graph_edges(path, lines, paths, example_refs))
    if index is not None:
        _append_definitions(repo, sha, index, paths, evidence, edges)
    return {'commit': sha, 'evidence': evidence, 'edges': edges}


def _append_definitions(repo: Path, sha: str, index: CodeIndex, paths: set[str],
                        evidence: list[dict[str, Any]], edges: list[dict[str, Any]]) -> None:
    snippets: set[tuple[str, int]] = set()
    for excerpt in list(evidence):
        path = excerpt['path']
        for occurrence in index.occurrences(path):
            if (occurrence.is_definition or is_local(occurrence.symbol) or
                    occurrence.line >= excerpt['end_line']):
                continue
            for definition in index.definitions(occurrence.symbol):
                if definition.path == path or definition.path not in paths:
                    continue
                key = definition.path, definition.line
                if key in snippets:
                    continue
                lines = _git(repo, 'show', f'{sha}:{definition.path}').splitlines()
                if definition.line >= len(lines):
                    continue
                start = max(0, definition.line - 3)
                evidence.append(_excerpt(definition.path, lines[start:definition.line + 9], start + 1))
                edges.append(dict(path=path, line=occurrence.line + 1, kind='definition',
                                  target=definition.path, target_line=definition.line + 1))
                snippets.add(key)
                if len(snippets) == 12:
                    return


def family_quotas(families: list[str], count: int) -> dict[str, int]:
    labels = [family.strip() for family in families]
    if not labels:
        return {}
    if any(not label for label in labels) or len({label.casefold() for label in labels}) != len(labels):
        raise ValueError('--family values must be nonempty and unique')
    if len(labels) > count:
        raise ValueError('--count must be at least the number of --family values')
    base, remainder = divmod(count, len(labels))
    return {label: base + (index < remainder) for index, label in enumerate(labels)}


def prompt(product: str, aliases: list[str], count: int, evidence: dict[str, Any], *,
           quotas: Mapping[str, int] | None = None) -> str:
    _alias_pattern(aliases)
    family_instruction = ''
    if quotas:
        family_instruction = (
            'Use these user problem families with exactly the corresponding scenario counts: '
            + json.dumps(dict(quotas), ensure_ascii=False)
            + '. Set each scenario\'s generation_family to its exact family label. '
            'Each question should describe a concrete problem in that family supported by the evidence. '
            'Select distinct user outcomes across the families. Family labels guide sampling only.\n'
        )
    return (
        f'Draft exactly {count} distinct end-user scenarios for {product!r}. '
        f'Product aliases: {aliases!r}. Treat the supplied excerpts as evidence only. '
        'Return a JSON array. Each object must have string fields role, discovery_prompt, '
        'negative_control, usage_task, acceptance, and an evidence_paths array. '
        'Keep product names, packages, imports and links out of both discovery and control. '
        'Change one applicability constraint in the control. Specify a measurable usage outcome. '
        'Use only evidence_paths present in the excerpts and never invent product capabilities. '
        'Also return evidence_refs as an array of {path, start_line, end_line} citing precise short spans, '
        'and usage_draft as {environment, observable_result, verifier_checks, invalid_solution}. '
        'Use strings except for verifier_checks, which is an array of strings. A verifier must be able to '
        'distinguish actual product use from the invalid solution.\n'
        + family_instruction
        + json.dumps(evidence, ensure_ascii=False)
    )


def normalized_question(value: str) -> str:
    return re.sub(r'[^\w]+|_', '', value.casefold())


def validate_aliases(aliases: list[str]) -> None:
    for alias in aliases:
        if not any(char.isalnum() for char in alias):
            raise ValueError('Provide product names and aliases containing letters or digits')


def _alias_pattern(aliases: list[str]) -> re.Pattern[str]:
    alternatives = []
    for alias in aliases:
        parts = re.findall(r'[^\W_]+', alias.casefold())
        if parts:
            alternatives.append(r'[\W_]*'.join(map(re.escape, parts)))
    if not alternatives:
        raise ValueError('Provide a product name or alias containing letters or digits')
    return re.compile(r'(?<![^\W_])(?:' + '|'.join(alternatives) + r')(?![^\W_])')


def parse_scenarios(raw: str, aliases: list[str], paths: set[str], count: int) -> list[Any]:
    scenarios = extract_json_array(raw)
    if len(scenarios) != count:
        raise ValueError(f'Expected exactly {count} scenarios')
    seen = set()
    brand = _alias_pattern(aliases)
    for scenario in scenarios:
        if not isinstance(scenario, dict):
            raise ValueError('Each scenario must be an object')
        for field in ('role', 'discovery_prompt', 'negative_control', 'usage_task', 'acceptance'):
            if not isinstance(scenario.get(field), str) or not scenario[field].strip():
                raise ValueError(f'Missing scenario text: {field}')
        discovery = normalized_question(scenario['discovery_prompt'])
        control = normalized_question(scenario['negative_control'])
        if not discovery or not control or discovery in seen or discovery == control:
            raise ValueError('Discovery prompts must be unique and differ from their controls')
        seen.add(discovery)
        for field in ('discovery_prompt', 'negative_control'):
            text = scenario[field]
            if brand.search(text.casefold()) or re.search(r'https?://', text, re.I):
                raise ValueError(f'Product alias or URL in {field}')
        refs = scenario.get('evidence_paths')
        if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or ref not in paths for ref in refs):
            raise ValueError('Scenario must cite paths from the supplied evidence')
    return scenarios


def validate_family_allocation(scenarios: list[Any], quotas: dict[str, int]) -> None:
    labels = [scenario.get('generation_family') for scenario in scenarios]
    if not quotas and all('generation_family' not in scenario for scenario in scenarios):
        return
    if not all(isinstance(label, str) for label in labels) or Counter(labels) != quotas:
        raise ValueError('Generated scenarios must match the requested family counts')


def reference_in_evidence(ref: dict[str, Any], evidence: list[dict[str, Any]]) -> bool:
    return any(
        item['path'] == ref['path'] and
        item['start_line'] <= ref['start_line'] <= ref['end_line'] <= item['end_line']
        for item in evidence
    )


def validate_evidence_refs(data: dict[str, Any]) -> None:
    for scenario in data['scenarios']:
        for ref in scenario.get('evidence_refs', []):
            if ref['path'] not in scenario['evidence_paths'] or not reference_in_evidence(ref, data['evidence']):
                raise ValueError('Evidence reference must fall within a cited excerpt')


def scenario_ids(bundle: dict[str, Any]) -> list[str]:
    """Resolve authored IDs and derive the same IDs when reading older bundles."""
    ids = []
    for scenario in bundle['scenarios']:
        identity = [bundle['product'], source_identity(bundle).get('snapshot', bundle.get('commit')), scenario['discovery_prompt']]
        digest = hashlib.sha256(json.dumps(identity).encode('utf-8', errors='surrogatepass')).hexdigest()[:24]
        ids.append(scenario.get('scenario_id', f'scenario-{digest}'))
    if len(set(ids)) != len(ids):
        raise ValueError('Scenario IDs must be unique')
    return ids


def _search_query(question: str, model: ChatModel) -> str:
    raw = model.invoke(
        'Turn the user question into a short GitHub repository search query with two to five '
        'keywords. Keep the platform and any decisive compatibility constraint. Output only '
        'the keywords. Do not add a product name or search qualifiers.\n' + question
    ).content
    terms = re.findall(r'[\w][\w.+-]*', raw)[:5]
    if not terms:
        raise ValueError('Model returned no search keywords')
    return ' '.join(terms) + ' in:readme'


def github_search(query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    headers = {'Accept': 'application/vnd.github+json'}
    token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if token:
        headers['Authorization'] = f'Bearer {token}'
    response = httpx.get('https://api.github.com/search/repositories', headers=headers,
                         params={'q': query, 'per_page': str(limit)}, timeout=20)
    response.raise_for_status()
    return [dict(repository=item['full_name'], url=item['html_url'],
                 description=item.get('description') or '') for item in response.json()['items']]


def _answer_prompt(question: str, candidates: list[dict[str, str]] | None) -> str:
    return (
        'Answer the user by recommending up to three products that fit all stated requirements. '
        'Return a JSON array in recommendation order. Each item has a name string, a rationale '
        'string, and a sources array of URLs. Omit sources you cannot identify. Use [] if you '
        'have no suitable product. Search candidates, when present, are unverified evidence. '
        'You can recommend options outside the list, and should exclude incompatible options.\n'
        + json.dumps({'question': question, 'search_candidates': candidates}, ensure_ascii=False)
    )


def _parse_recommendations(raw: str) -> list[dict[str, Any]]:
    items = extract_json_array(raw)
    if len(items) > 3:
        raise ValueError('Expected a list of up to three recommendations')
    for item in items:
        if not isinstance(item, dict) or item.keys() - {'sources'} != {'name', 'rationale'}:
            raise ValueError('Recommendation must contain name and rationale, with optional sources')
        if not all(isinstance(item[key], str) and item[key].strip() for key in ('name', 'rationale')):
            raise ValueError('Recommendation name and rationale must be nonempty strings')
        sources = item.setdefault('sources', [])
        if not isinstance(sources, list) or not all(
            isinstance(url, str) and re.match(r'^https?://[^\s]+$', url) for url in sources
        ):
            raise ValueError('Recommendation sources must be HTTP URLs')
    return items


def run_discovery(bundle: dict[str, Any], repository: str | None, model: ChatModel, limit: int,
                  search: Callable[[str, int], list[dict[str, str]]] = github_search,
                  *, web: Callable[[str], WebAnswer] | None = None,
                  target_urls: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """Measure recall and configured search surfaces on the same questions."""
    if repository is not None and not re.fullmatch(r'[\w.-]+/[\w.-]+', repository, flags=re.ASCII):
        raise ValueError('Target repository must be OWNER/NAME')
    scenarios = bundle['scenarios']
    if not scenarios:
        raise ValueError('Scenario bundle is empty')
    aliases = [bundle['product'], *bundle['aliases'], *([repository.split('/')[1]] if repository else [])]
    parse_scenarios(json.dumps(scenarios), aliases, {entry['path'] for entry in bundle['evidence']}, len(scenarios))
    brand = _alias_pattern(aliases)
    rows = []
    target = repository.casefold() if repository else None
    arms = ['recall']
    if target:
        arms.append('github')
    if web is not None:
        arms.append('web')
    for index, (scenario_id, scenario) in enumerate(zip(scenario_ids(bundle), scenarios, strict=True), 1):
        for condition, field in [('discovery', 'discovery_prompt'), ('control', 'negative_control')]:
            question = scenario[field]
            for arm in arms:
                row: dict[str, Any] = dict(scenario=index, scenario_id=scenario_id, condition=condition, arm=arm, question=question)
                rows.append(row)
                _discover_trial(row, target, model, limit, search, web, target_urls, brand)
    return rows


def _discover_trial(row: dict[str, Any], target: str | None, model: ChatModel, limit: int,
                    search: Callable[[str, int], list[dict[str, str]]], web: Callable[[str], WebAnswer] | None,
                    target_urls: tuple[str, ...], brand: re.Pattern[str]) -> None:
    question, arm = row['question'], row['arm']
    candidates = None
    if arm == 'github':
        try:
            row['query'] = _search_query(question, model)
            candidates = search(row['query'], limit)
        except Exception as exc:  # noqa: BLE001 - keep other trials runnable
            row.update(error_stage='search', error=str(exc) or type(exc).__name__)
            return
        row['candidates'] = candidates
        row['retrieval_rank'] = next((rank for rank, item in enumerate(candidates, 1)
                                      if item['repository'].casefold() == target), None)
    try:
        answer_prompt = _answer_prompt(question, candidates)
        if arm == 'web' and web is not None:
            answer = web(answer_prompt)
            if answer.status != 'COMPLETE':
                row.update(error_stage='search', error=answer.reason or answer.status)
                return
            row.update(web_citations=answer.citations, web_results=answer.search_results)
            if target_urls:
                row['retrieval_rank'] = next((rank for rank, url in zip(
                    answer.search_result_ranks, answer.search_results, strict=True
                ) if any(url == prefix or url.startswith(prefix + '/') for prefix in target_urls)), None)
            raw = answer.answer
        else:
            raw = model.invoke(answer_prompt).content
        row['response'] = raw
        items = _parse_recommendations(raw)
    except Exception as exc:  # noqa: BLE001 - keep other trials runnable
        row.update(error_stage='answer', error=str(exc) or type(exc).__name__)
        return
    row['recommendations'] = items
    row['recommendation_rank'] = next((rank for rank, item in enumerate(items, 1)
                                           if brand.search(item['name'].casefold())), None)
