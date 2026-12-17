# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Factory for creating documentation source clients from CLI flag values."""

import errno
import os
from pathlib import Path
from typing import Optional

from dokimi.files import InputError

from . import MCPClient


def _require_listable(doc_source: str, path: Path) -> None:
    """#1207: a directory of the tree that cannot be listed is an input error, not a smaller doc set."""
    from dokimi.digest_entries import listed_entries

    try:
        listed_entries(path)
    except OSError as exc:
        raise InputError(f"doc source {doc_source}: cannot list {exc.filename or path}: {exc.strerror or exc}") from exc


def require_local_doc_source(doc_source: str) -> None:
    """#1086: a `local:<path>` or `okf:<path>` source whose path is missing is an input error, not default seed topics.

    #1207: so is a directory of its tree that cannot be listed (the root included once it passes the checks above),
    which the message names. A directory with no doc files, or a file that cannot be read, is not refused here.
    """
    prefix = next((p for p in ("local:", "okf:") if doc_source.startswith(p)), None)
    if prefix is None:
        return
    local_path = doc_source[len(prefix):]
    path = Path(local_path)
    try:
        if not path.exists():
            path.stat()  # Python 3.14 `exists` answers False for any OSError; `stat` raises the real one
    except (ValueError, OSError) as exc:
        if not isinstance(exc, ValueError) and exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG):
            raise InputError(f"doc source {doc_source}: cannot read {local_path}: {exc}") from exc
        raise InputError(f"doc source path does not exist: {doc_source}") from exc
    try:
        # present but mode 000, say; a directory also needs search (X_OK) to open what it lists
        mode = os.R_OK | os.X_OK if path.is_dir() else os.R_OK
        unreadable = os.access(path, os.F_OK) and not os.access(path, mode)
    except ValueError:  # a name the OS cannot encode (lone surrogate): exists() already accepted it
        unreadable = False
    if not unreadable and path.is_dir():
        _require_listable(doc_source, path)
    if unreadable:
        raise InputError(f"doc source {doc_source}: cannot read {local_path}: permission denied")


_PREFIXED_SOURCES = ("local:", "url:", "okf:", "mcp:")


def _unknown_format_message(doc_source: str) -> str:
    return (
        f"Unknown --doc-source format: '{doc_source}'. "
        "Valid formats: 'context7', 'local:<path>', 'url:<url>', 'okf:<path>', 'mcp:<ref>'"
    )


_EMPTY_TARGET = {
    "local:": "'local:' source requires a path, e.g. 'local:/path/to/docs'",
    "url:": "'url:' source requires a URL, e.g. 'url:https://example.com/docs'",
    "okf:": "'okf:' source requires a path, e.g. 'okf:/path/to/okf-bundle'",
}


def require_known_doc_source_format(doc_source: str) -> None:
    """#1988: a ``--doc-source`` that is no ``context7``, has no known prefix, or has nothing after its prefix that
    ``create_doc_source_client`` could use (an empty path or URL, an ``mcp:`` ref that does not parse) is an input error.

    Builds no client, so a command can refuse the value before its first paid step. Whether a path exists, a URL
    answers or an MCP server starts is not checked here."""
    if doc_source != "context7" and not doc_source.startswith(_PREFIXED_SOURCES):
        raise InputError(_unknown_format_message(doc_source))
    for prefix, message in _EMPTY_TARGET.items():
        if doc_source == prefix:
            raise InputError(message)
    if doc_source.startswith("mcp:"):
        try:
            _parse_mcp_ref(doc_source[len("mcp:"):])
        except ValueError as exc:
            raise InputError(str(exc)) from exc


def _context7_settings() -> dict:
    """#1291: ``timeout`` of the ``context7:`` block of the runtime config, when it sets it.

    The block's ``endpoint`` is the MCP URL, not the REST base URL of ``Context7Client``, so it is not passed.
    ``max_retries`` is not passed either: ``Context7Client`` makes one request and never reads it."""
    import yaml

    from dokimi.config import load_products_config, runtime_config_path

    path = runtime_config_path()
    try:
        # the loader reads a falsy root (`[]`, `false`, `0`) as an empty mapping, so the root is checked here first
        root = yaml.safe_load(path.read_text(encoding="utf-8"))
        if root is not None and not isinstance(root, dict):
            raise ValueError(f"products config root must be a mapping: {path}")
        block = load_products_config(path).context7
        block = {} if block is None else block
    except (yaml.YAMLError, ValueError, OSError, RecursionError) as exc:  # RecursionError: deep nesting
        raise InputError(f"{path}: cannot read the runtime config: {exc} (#1291)") from exc
    if not isinstance(block, dict):
        raise InputError(f"{path}: 'context7' must be a mapping (#1291)")
    settings = {}
    if "timeout" in block:
        value = block["timeout"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise InputError(f"{path}: context7.timeout must be a whole number of at least 1, got {value!r} (#1291)")
        settings["timeout"] = value
    return settings


def create_doc_source_client(
    doc_source: str,
    cache_dir: Optional[Path] = None,
) -> MCPClient:
    """
    Create an MCP client from a ``--doc-source`` string.

    Supported formats
    -----------------
    ``context7``
        Use the Context7 cloud API (default).  Requires internet access.

    ``local:<path>``
        Load documentation from a local directory or file.
        ``<path>`` may be absolute or relative to the current working directory.
        Supports ``.md``, ``.rst``, ``.txt``, ``.html`` and ``.htm`` files.

    ``url:<url>``
        Fetch documentation from an arbitrary URL, split into paragraphs,
        and return the most query-relevant chunks.

    ``okf:<path>``
        Load a Google OKF (Open Knowledge Format) bundle: a directory of
        Markdown files with YAML frontmatter.  The frontmatter is scored as
        additional retrieval signal and passed through as each chunk's
        ``metadata``.  ``<path>`` may be absolute or relative.

    ``mcp:<ref>``
        Retrieve documentation through a real MCP server (tool-call protocol).
        ``<ref>`` selects the transport and target, with optional ``;``-separated
        options::

            mcp:cmd=npx -y @upstash/context7-mcp
            mcp:http=https://mcp.context7.com/mcp;tool=get-library-docs
            mcp:sse=https://example.com/sse;id=uxlfoundation/oneTBB

        Options: ``tool=`` (docs tool), ``resolve=`` (resolve tool), ``id=``
        (fixed library id). Requires ``pip install mcp``.

    Parameters
    ----------
    doc_source:
        Source descriptor string (see formats above).
    cache_dir:
        Optional cache directory.  Used by Context7Client and URLClient.
        Defaults to ``.cache/<source-type>``.

    Returns
    -------
    MCPClient
        A fully-configured client ready to call ``get_library_docs()``.

    Raises
    ------
    ValueError
        If *doc_source* is not recognised.
    InputError
        If ``context7`` is chosen and the runtime config cannot be read or its
        ``context7.timeout`` is not a whole number of at least 1.

    Examples
    --------
    >>> client = create_doc_source_client("context7")
    >>> client = create_doc_source_client("local:/docs/onetbb")
    >>> client = create_doc_source_client("url:https://spec.example.com/api.html")
    >>> client = create_doc_source_client("okf:/docs/onetbb-okf-bundle")
    """
    if doc_source == "context7":
        from .context7 import Context7Client
        _cache = cache_dir or Path(".cache/context7")
        return Context7Client(cache_dir=_cache, **_context7_settings())

    if doc_source.startswith("local:"):
        from .local_markdown import LocalMarkdownClient
        path_str = doc_source[len("local:"):]
        if not path_str:
            raise ValueError(_EMPTY_TARGET["local:"])
        return LocalMarkdownClient(Path(path_str))

    if doc_source.startswith("url:"):
        from .url_client import URLClient
        url = doc_source[len("url:"):]
        if not url:
            raise ValueError(_EMPTY_TARGET["url:"])
        _cache = cache_dir or Path(".cache/url")
        return URLClient(url=url, cache_dir=_cache)

    if doc_source.startswith("okf:"):
        from .okf_client import OKFClient
        path_str = doc_source[len("okf:"):]
        if not path_str:
            raise ValueError(_EMPTY_TARGET["okf:"])
        return OKFClient(Path(path_str))

    if doc_source.startswith("mcp:"):
        return _build_mcp_protocol_client(doc_source[len("mcp:"):])

    raise ValueError(_unknown_format_message(doc_source))


def resolve_library_id_for_product(
    product: str,
    client: MCPClient,
    explicit_id: Optional[str] = None,
    registry=None,
) -> str:
    """Resolve the doc-source library id to use for *product*.

    Four steps, in order:

    1. ``explicit_id`` — whatever the caller passed as ``--context7-id``.
    2. the ``;id=`` of an ``mcp:`` source (the client's ``default_library_id``):
       like the flag, the caller's own choice, so it goes before the registry.
    3. ``context7_id`` declared for the product in ``products.yaml``, when the
       product is registered (registry lookup is case-insensitive, so
       ``oneTBB`` finds the ``onetbb`` entry). A registered product that
       declares none is an error for any client with
       ``requires_declared_library_id``: a registry key is not an id, and a key
       such as ``mkl_extensions`` would otherwise pass Context7's website-form
       check verbatim and retrieve nothing.
    4. the client's own ``resolve_library_id``, for a name that is not a
       registry key at all. Local sources return their own path;
       :class:`~dokimi.mcp.context7.Context7Client` raises
       ``ValueError`` for an unqualified name, naming both options above.

    Args:
        product: Product name or registry key.
        client: Doc-source client to fall back to.
        explicit_id: Library id given on the command line, if any.
        registry: Registry to consult; defaults to the bundled
            ``products.yaml`` via :class:`ProductRegistry`.
    """
    if explicit_id:
        return explicit_id

    source_id = getattr(client, "default_library_id", None)
    if source_id:
        return source_id

    if registry is None:
        from dokimi.registry import ProductRegistry
        registry = ProductRegistry()

    if product in registry:
        declared = registry.get(product).context7_id
        if declared:
            return declared
        if getattr(client, "requires_declared_library_id", False):
            raise ValueError(
                f"product '{product}' is registered but declares no "
                "'context7_id', and a registry key is not a Context7 library "
                "id (Context7 ids look like 'uxlfoundation/oneTBB' or "
                "'intelpython_github_io_dpnp'). Either add 'context7_id:' to "
                f"the '{product}' entry in products.yaml, or pass "
                "--context7-id on the command line."
            )

    return client.resolve_library_id(product)


def _build_mcp_protocol_client(ref: str):
    """Parse an ``mcp:`` reference into an MCPProtocolClient.

    Grammar: ``<transport>=<target>[;key=value...]`` where transport is one of
    ``cmd`` (stdio), ``http``, or ``sse``. Recognised options: ``tool``,
    ``resolve``, ``id``.
    """
    from .mcp_protocol import MCPProtocolClient

    transport_key, target, options = _parse_mcp_ref(ref)
    docs_tool, resolve_tool, library_id = options.get("tool"), options.get("resolve"), options.get("id")

    if transport_key == "cmd":
        argv = target.split()
        return MCPProtocolClient(
            transport="stdio", command=argv[0], args=argv[1:],
            docs_tool=docs_tool, resolve_tool=resolve_tool, default_library_id=library_id,
        )
    return MCPProtocolClient(
        transport=transport_key, url=target,
        docs_tool=docs_tool, resolve_tool=resolve_tool, default_library_id=library_id,
    )


def _parse_mcp_ref(ref: str) -> tuple[str, str, dict[str, str]]:
    """The transport key, target and options of an ``mcp:`` reference; a ref the client cannot be built from is a ValueError.

    Builds no client, so ``require_known_doc_source_format`` can refuse such a ref before a command's first paid step."""
    parts = ref.split(";")
    head = parts[0].strip()
    options = {}
    for opt in parts[1:]:
        if "=" in opt:
            k, _, v = opt.partition("=")
            options[k.strip()] = v.strip()

    if "=" not in head:
        raise ValueError(
            f"Invalid mcp ref: '{ref}'. Expected 'cmd=<command>', 'http=<url>', "
            "or 'sse=<url>'."
        )
    transport_key, _, target = head.partition("=")
    transport_key = transport_key.strip()
    target = target.strip()

    if transport_key == "cmd":
        if not target.split():
            raise ValueError("mcp 'cmd=' requires a command, e.g. 'cmd=npx -y @upstash/context7-mcp'")
    elif transport_key in ("http", "sse"):
        if not target:
            raise ValueError(f"{transport_key} transport requires a 'url'")
    else:
        raise ValueError(
            f"Unknown mcp transport '{transport_key}' in '{ref}'. "
            "Use 'cmd=', 'http=', or 'sse='."
        )
    return transport_key, target, options
