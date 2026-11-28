"""Ports: the interfaces the domain, the agent and the service depend on (brief section 4.3).

Core code talks only to these protocols. Adapters live in :mod:`kestrel.adapters`, and
``factory.py`` is the only place that chooses them. Each port has a contract suite under
``tests/contract`` that every adapter must pass.
"""
