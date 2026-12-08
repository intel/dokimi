# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Context7 MCP client implementation."""

import urllib.parse
from typing import List, Dict, Any, Optional
import httpx
from pathlib import Path
import hashlib
import logging
import re
from datetime import datetime, timezone

from dokimi.files import InputError
from dokimi.process_io import joined_pairs

from . import MCPClient, MCPConnectionError, MCPLibraryNotFoundError
from .utils import read_cache_text, write_cache_text

logger = logging.getLogger(__name__)

#: An answer shorter than this (stripped) is an error stub or an empty answer, never stored or replayed.
MIN_DOC_CHARS = 100
_INDEX_PATH = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*")


def index_path(value: str) -> str:
    """Accept the exact path from a Context7 library page."""
    path = value.removeprefix("/")
    if not _INDEX_PATH.fullmatch(path):
        raise InputError("--context7-index needs a Context7 path such as org/repo or websites/docs_id")
    return path.casefold()


def index_observation(path: str) -> dict:
    path = index_path(path)
    record = f"https://context7.com/{path}"
    try:
        response = httpx.get("https://context7.com/api/v2/libs/search", timeout=20,
                             params={"libraryName": path, "query": f"Documentation for {path}"})
        if response.status_code != 200:
            return {"status": "INCONCLUSIVE", "reason": f"Context7 returned HTTP {response.status_code}", "record": record}
        matches = [row for row in response.json()["results"] if row["id"].casefold() == f"/{path}"]
        if not matches:
            return {"status": "INCONCLUSIVE", "reason": "Context7 search did not return the exact index", "record": record}
        [match] = matches
        if match.get("state") != "finalized":
            return {"status": "INCONCLUSIVE", "reason": "Context7 index is not finalized", "record": record}
        updated = datetime.fromisoformat(match["lastUpdateDate"]).date()
    except httpx.HTTPError:
        return {"status": "INCONCLUSIVE", "reason": "could not reach Context7", "record": record}
    except (AttributeError, KeyError, TypeError, ValueError):
        return {"status": "INCONCLUSIVE", "reason": "Context7 returned no usable index timestamp", "record": record}
    age = (datetime.now(timezone.utc).date() - updated).days
    if age < 0:
        return {"status": "INCONCLUSIVE", "reason": "Context7 timestamp is in the future", "record": record}
    return {"status": "COMPLETE", "updated": updated.isoformat(), "age_days": age, "record": record}


def _is_stub(content: str) -> bool:
    return len(content.strip()) < MIN_DOC_CHARS


def _read_cached(cache_file: Path) -> Optional[str]:
    """The answer stored at *cache_file*, or ``None`` for a miss; a stored stub is warned about."""
    content = read_cache_text(cache_file)
    if content is not None and _is_stub(content):
        logger.warning(f"Ignoring cache entry {cache_file}: {len(content)} chars, an error stub "
                       "or an empty answer; fetching again")
        return None
    return content


class Context7Client(MCPClient):
    """
    Context7 documentation retrieval client.
    
    Context7 provides curated documentation for popular libraries
    via a simple HTTP API optimized for LLM consumption.
    """

    # Context7 ids are minted by Context7, not derived from a product name.
    requires_declared_library_id = True


    def __init__(
        self, 
        endpoint: str = "https://context7.com",
        cache_dir: Optional[Path] = None,
        timeout: int = 30,
        max_retries: int = 3
    ):
        """
        Initialize Context7 client.
        
        Args:
            endpoint: Base URL for Context7 API
            cache_dir: Directory for caching responses (None = no cache)
            timeout: Request timeout in seconds
            max_retries: Number of retry attempts
        """
        self.endpoint = endpoint.rstrip('/')
        self.cache_dir = cache_dir
        self.timeout = timeout
        self.max_retries = max_retries
        
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
    
    def resolve_library_id(self, library_name: str) -> str:
        """
        Pass an already-qualified Context7 library ID through, or fail loudly.

        A Context7 ID is either ``<org>/<repo>`` for a GitHub-backed library
        or ``<host>_<path>`` for a documentation website (for example
        ``intelpython_github_io_dpnp``). Neither can be derived from a bare
        product name, so an unqualified name is an error rather than a guess:
        a guessed ID is well-formed but usually does not exist, and the run
        then completes with empty retrieval attributed to the doc source.

        The website form is indistinguishable from a registry key that happens
        to contain an underscore (``mkl_extensions``), so a *registered*
        product is never routed here: ``requires_declared_library_id`` makes
        :func:`dokimi.mcp.factory.resolve_library_id_for_product`
        raise for a registered product with no ``context7_id``. What reaches
        this method is a name the caller typed, and an underscored one is
        taken at its word as a website ID.

        Args:
            library_name: Qualified Context7 library ID.

        Returns:
            The same ID, unchanged.

        Raises:
            ValueError: If *library_name* is not a qualified Context7 ID.
        """
        name = library_name.strip()

        # GitHub repo form (org/repo) or website form (no slash, underscores).
        if "/" in name or "_" in name:
            return name

        raise ValueError(
            f"'{library_name}' is not a Context7 library ID. Context7 IDs look "
            "like 'uxlfoundation/oneTBB' (GitHub repo) or "
            "'intelpython_github_io_dpnp' (docs website), and cannot be derived "
            "from a product name. Either declare 'context7_id:' for the product "
            "in products.yaml, or pass --context7-id on the command line."
        )

    def get_library_docs(
        self, 
        library_id: str, 
        query: str,
        max_results: int = 5,
        max_tokens: int = 8000
    ) -> List[Dict[str, Any]]:
        """
        Retrieve relevant documentation chunks for a query.
        
        Args:
            library_id: Library identifier (e.g., "uxlfoundation/oneTBB")
            query: Search query (question or topic)
            max_results: Maximum number of chunks (Context7 returns merged text)
            max_tokens: Maximum tokens to retrieve
            
        Returns:
            List with single merged doc chunk:
            [{"content": str, "source": str, "library_id": str, "query": str}]
        """
        # Check cache first
        if self.cache_dir:
            cache_key = hashlib.sha256(
                f"{library_id}:{query}:{max_tokens}".encode("utf-8", "surrogatepass")
            ).hexdigest()
            cache_file = self.cache_dir / f"{cache_key}.txt"
            content = _read_cached(cache_file)
            if content is not None:
                logger.info(f"Cache hit for {library_id} query: {query[:50]}...")
                return [{
                    "content": content,
                    "source": "context7_cache",
                    "library_id": library_id,
                    "query": query,
                    "cached": True
                }]
        
        # Fetch from Context7
        # Support both GitHub repos (uxlfoundation/oneTBB) and websites (intelpython_github_io_dpnp)
        # Website IDs: no slash + (underscore OR 'github_io' pattern)
        # This avoids misclassifying GitHub repos with underscores (e.g., some_org/repo)
        is_website = "/" not in library_id and ("_" in library_id or "github_io" in library_id)
        # A surrogate pair is one character, a lone surrogate is %3F.
        path_id = urllib.parse.quote(joined_pairs(library_id), safe="/%:@!$&'()*+,;=-._~", errors="replace")
        topic = urllib.parse.quote(joined_pairs(query), errors="replace")

        if is_website:
            # Website format: websites/intelpython_github_io_dpnp
            url = (
                f"{self.endpoint}/websites/{path_id}/llms.txt"
                f"?tokens={max_tokens}"
                f"&topic={topic}"
            )
        else:
            # GitHub repo format: uxlfoundation/oneTBB (or some_org/repo)
            url = (
                f"{self.endpoint}/{path_id}/llms.txt"
                f"?tokens={max_tokens}"
                f"&topic={topic}"
            )
        
        logger.info(f"Fetching from Context7: {library_id} query={query[:50]}...")
        
        try:
            response = httpx.get(url, timeout=self.timeout, follow_redirects=True)
            response.raise_for_status()
            content = response.text
            
            # Context7 sometimes returns HTML or error text with HTTP 200
            # Basic validation: check if response looks like documentation
            if content.startswith(("<!DOCTYPE", "<html")):
                raise MCPLibraryNotFoundError(
                    f"Context7 returned HTML (library not found?): {library_id}"
                )
            
            if _is_stub(content):
                logger.warning(f"Context7 returned suspiciously short response: {len(content)} chars, "
                               "not cached")
            elif self.cache_dir and write_cache_text(cache_file, content):
                logger.info(f"Cached response to {cache_file}")
            
            return [{
                "content": content,
                "source": "context7",
                "library_id": library_id,
                "query": query,
                "cached": False,
                "url": url
            }]
            
        except (MCPLibraryNotFoundError, MCPConnectionError):
            raise  # re-raise our own exceptions as-is
        
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise MCPLibraryNotFoundError(
                    f"Library not found in Context7: {library_id}"
                ) from e
            raise MCPConnectionError(f"Context7 HTTP error: {e}") from e

        except httpx.TimeoutException as e:
            raise MCPConnectionError(f"Context7 request timeout after {self.timeout}s") from e

        except Exception as e:
            raise MCPConnectionError(f"Context7 request failed: {e}") from e
    
    # A remote source has nothing local to probe, so the caller must name the library
    # (MCPClient.check_connection documents this exception to its signature).
    def check_connection(self, library_id: str, query: str = "overview") -> bool:  # type: ignore[override]
        """
        Verify that Context7 is accessible, by probing a caller-named library.

        Unlike the other doc-source clients this one has nothing local to
        check, so the probe target is a parameter: the caller names a library
        ID it expects to exist (for example the product's ``context7_id``).

        Args:
            library_id: Qualified Context7 library ID to probe.
            query: Topic to ask for; any term the library documents will do.

        Returns:
            True if connection is successful
        """
        try:
            docs = self.get_library_docs(
                library_id,
                query,
                max_tokens=500
            )
            return len(docs) > 0 and len(docs[0]["content"]) > 0
        except Exception as e:  # noqa: BLE001 - logged; a connection check answers False
            logger.error(f"Context7 connection check failed: {e}")
            return False


def create_context7_client(cache_dir: Optional[Path] = None) -> Context7Client:
    """
    Factory function to create a Context7 client with default settings.
    
    Args:
        cache_dir: Cache directory (defaults to .cache/context7)
    
    Returns:
        Configured Context7Client instance
    """
    if cache_dir is None:
        cache_dir = Path(".cache") / "context7"
    
    return Context7Client(cache_dir=cache_dir)
