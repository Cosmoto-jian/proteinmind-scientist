---
name: public-pdb-structure
description: Look up an available RCSB PDB structure and show chain A in ProteinMind's 3D Results panel. Use for PDB IDs 6B3R, 4AKE, or 1AKE.
---

Call `public_structure` with the uppercase accession as `action`. The tool returns the chain, count of resolved Cα atoms, and the RCSB PDB entry. A successful call updates Results for this conversation.

For 6B3R, identify the entry as mouse Piezo1 and the preview as the resolved Cα trace of chain A. For 4AKE and 1AKE, identify the entry as E. coli adenylate kinase. If an accession is unavailable, say so and point to its public RCSB entry when appropriate. A structure preview provides deposited coordinates. It does not establish conformational preferences, dynamics, or sequence alignments.
