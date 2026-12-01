"""Compile the approved corpus using subscription-backed generation and real embeddings."""
import json
import os
from pathlib import Path
import subprocess
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from support import EXPERIMENT, ARTIFACTS, safe_env, load_env, embedding_gateway, save


def main():
    load_env()
    corpus = json.loads((EXPERIMENT / 'corpus.json').read_text())
    if corpus['document_count'] != 30:
        raise ValueError('approved_corpus_count_required')
    root = EXPERIMENT / 'wiki'
    root.mkdir(exist_ok=True)
    server, configuration = embedding_gateway()
    env = {**safe_env(), **configuration}
    env['PATH'] = str(EXPERIMENT / 'bin') + os.pathsep + env['PATH']
    cli = str(EXPERIMENT / 'node_modules/.bin/llmwiki')
    try:
        for doc in corpus['documents']:
            # Ingest is credential-free and idempotent for unchanged source content.
            subprocess.run([cli, 'ingest', str(EXPERIMENT / 'sources' / doc['file'])], cwd=root, env=env, check=True)
        if {p.name for p in (root / 'sources').glob('*.md')} != {d['file'] for d in corpus['documents']}:
            raise ValueError('ingested_sources_do_not_match_exact_30_document_manifest')
        log = ARTIFACTS / 'compile.log'
        with log.open('a') as stream:
            result = subprocess.run([cli, 'compile', '--provider', 'codex-agent', '--concurrency', '2',
                '--instructions', str(EXPERIMENT / 'compile-instructions.txt')], cwd=root, env=env,
                stdout=stream, stderr=subprocess.STDOUT)
        save(ARTIFACTS / 'compile-execution.json', {'returncode': result.returncode, 'provider': 'codex-agent',
             'model': 'gpt-6.1-sol', 'reasoning_effort': 'low', 'compiler': '1.4.2'})
        if result.returncode:
            raise RuntimeError('compilation_failed_see_private_log')
        print('compilation: completed', flush=True)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
