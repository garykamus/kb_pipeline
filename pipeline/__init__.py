"""
Enterprise KB ingestion pipeline — reference implementation.

Layout:
  pipeline/
    models.py            Data classes shared across all stages
    cleanup/             Part I — three-pass cleanup
    chunking/            Part II — four strategies + seven techniques
    metadata/            Part III — triangulation + enrichment
    transform/           Part IV — crawler + stage orchestrator

Entry point for end-to-end use: pipeline.transform.process_batch
"""
from pipeline import models, cleanup, chunking, metadata, transform

__all__ = ["models", "cleanup", "chunking", "metadata", "transform"]
