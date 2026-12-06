#!/usr/bin/env python3
"""Strict Noteful package 1.21 to PDF converter."""
from strict_decoder import convert_strict as convert

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source');p.add_argument('destination')
    a=p.parse_args();convert(a.source,a.destination)
