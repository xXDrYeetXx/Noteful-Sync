#!/usr/bin/env python3
"""Noteful package 1.21 to PDF converter; best effort by default in CLI/worker."""
from strict_decoder import convert_strict as convert
from partial_decoder import best_effort

if __name__=='__main__':
    import argparse,json
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source');p.add_argument('destination');p.add_argument('--strict',action='store_true')
    a=p.parse_args()
    if a.strict:convert(a.source,a.destination)
    else:
        result=best_effort(a.source,a.destination)
        print(json.dumps(result))
