"""Compatibility for baseline builder tests. The delivered project is already assembled.
The previous builder is retained as reference; it is not the current release installer.
"""
from build_tb003_reference import MANIFEST, blob_hash, build, verify_base, safe_extract, harden_config
if __name__=='__main__':
    raise SystemExit('Already assembled. Run main.py or main.py preview; do not rebuild from the old overlay.')
