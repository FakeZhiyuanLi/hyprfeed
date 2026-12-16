"""Adapters for sources that say WHAT HAPPENED without being sources of fact.

A discovery adapter turns someone else's index of the news — a newsletter, an
aggregator — into candidates pointing at the ORIGINAL articles. Nothing here
ever supplies text a claim is checked against: `report` fetches the publisher
and `verify` judges against that.

Not under stages/ because stages never import each other, and `find` is the
stage that consumes these.
"""
