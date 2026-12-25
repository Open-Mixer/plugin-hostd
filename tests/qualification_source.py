# SPDX-License-Identifier: GPL-3.0-or-later
# The qualification domain as domain_source.py finds it: its document, its words, and a scratch copy with one change.
import domain_source
from domain_source import rename_word, search_path  # noqa: F401 (the names this module's readers use)

DOMAIN = "qualification"


def source_dir():
    """the contract directory that holds the qualification domain"""
    return domain_source.source_dir(DOMAIN)


def document():
    return domain_source.document(DOMAIN)


def fixture(root, edit=None, name="fixture"):
    """a scratch contract directory root/<name> holding the domain, its catalogs, and edit(document) applied; its path"""
    return domain_source.fixture(root, DOMAIN, edit, name)


def words(item):
    return domain_source.words(DOMAIN, item)
