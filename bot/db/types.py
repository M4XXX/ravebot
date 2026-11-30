"""Shared database types for the repository functions."""
import asyncpg
from asyncpg.pool import PoolConnectionProxy

# What a repository function can run its SQL on: the pool, a connection, or the
# connection proxy that ``pool.acquire()`` hands out (inside a transaction).
Executor = asyncpg.Pool | asyncpg.Connection | PoolConnectionProxy
