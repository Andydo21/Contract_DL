# Response to Reviewers — EAI INISCOM 2027 Camera-Ready Revision

We sincerely thank all three reviewers for their constructive and detailed feedback. We have carefully revised the manuscript (now **14 pages** in Springer LNICST format, including references) to address every point raised. Below is a point-by-point summary of the revisions.

---

## Review #1

1. **Clarify drawbacks/limitations of prior document-understanding studies motivating this work (Sect. 2):**
   - Expanded Sect. 2 (*Document understanding and its limitations*) to explicitly contrast our approach against LayoutLMv3 (requires task-specific fine-tuning and keeps structure implicit), page-image VLM QA / ColPali-to-VLM pipelines (>2,700 visual tokens/page and attribute leakage on dense tables/footnotes), and flat-chunk RAG (breaks row–column alignment and detaches footnotes).
2. **Discuss alternative seed selection methods (Sect. 3.2):**
   - Added a discussion in Sect. 3.2 (*Seed selection and alternatives*) comparing our lexicographic greedy rule with Maximal Marginal Relevance (MMR), Determinantal Point Processes (DPPs), and learned listwise/submodular selectors, and explaining why we chose a training-free, deterministic coverage-first rule.
3. **Discuss OCR post-processing methods used (Sect. 3.1):**
   - Added an explicit description of our OCR post-processing steps in Sect. 3.1 (*Page rendering, OCR post-processing, and tables*): Unicode NFC and whitespace normalization, decoding-loop/token-budget detection with enlarged-crop retry, low-temperature contrast-enhanced retry for figure text, TATR-to-ruling-line reconciliation with structural validation and empty-cell retry, and quarantining of persistently failing regions.
4. **Elaborate on applicable technical document types, including ITU/IEEE standards (Sect. 5):**
   - Added a dedicated paragraph in Sect. 5 (*Applicable technical document types*) explicitly addressing **ITU-T Recommendations** and **IEEE standards**, explaining how their numbered clause hierarchies, normative tables, and footnotes map to our pipeline, and noting two targeted extensions (multi-level header trees and typed cross-clause reference edges).
5. **Clarify how performance is affected by the number of pages processed (Sect. 4.2):**
   - Added a scaling analysis in Sect. 4.2 (*Page-count scaling and error analysis*): offline extraction scales linearly at ~19 s/page (median, RTX 3050 Ti 4 GB) with per-page hash caching so updates reprocess only changed pages; online retrieval/answering latency is bounded and sub-linear in corpus page count under fixed top-$k$ limits and the 6,000-token ceiling, though larger corpora increase graph size and distractor density.
6. **Discuss multilingual document processing (Sect. 5):**
   - Added a dedicated paragraph in Sect. 5 (*Multilingual processing*) noting that Surya 2, BGE-M3, `bge-reranker-v2-m3`, GLiNER-RelEx-multi, and Qwen2.5-VL are already multilingual (enabling Vietnamese queries over English manuals in our pilot), and outlining language-aware OCR routing for mixed/non-Latin scripts as future work.

---

## Review #2

1. **Improve readability of Figure 2 (labels and annotations too small):**
   - Replaced Figure 2 with an enhanced high-contrast version (`figures/vs050_p2_regions_hd.png`) rendered wider (`0.72\textwidth`), with enlarged bottom legend labels and bold callout badges `(A)–(D)` highlighting figure inner OCR, the cell-aware specification table, footnotes, and bottom contact blocks.
2. **Experiment numbering E1, E2, E4 missing E3 (Sect. 4.1):**
   - Corrected the numbering throughout the manuscript (Sect. 1, Sect. 3.3, Sect. 4.1, Sect. 4.2, and Tables) to **E1 (Evidence format), E2 (Graph expansion), and E3 (Visual input)**.
3. **Clarify main differences between Hierarchical Evidence Pods and existing structure-aware RAG (Sect. 2):**
   - Added an explicit 4-point comparison in Sect. 2 (*Structure-aware RAG vs. Hierarchical Evidence Pods*) contrasting our deterministic per-document source-bound graph, cell-aware Markdown grids with explicit `merged_cells` metadata, separation of layout facts vs. similarity proposals, and heading-scoped ID-labelled pods against GraphRAG and prior table/tree RAG approaches.
4. **Clarify "manual answer accuracy" in Table 6 for consistency with Sect. 4.1:**
   - Updated the caption of Table 5 (now `tab:e3`, formerly Table 6) to state *"answer accuracy under the Sect. 4.1 LLM-assisted rubric verified by the first author (partial = 0.5)"*, matching Sect. 4.1 exactly.
5. **Clarify how the 20 technical documents and 50 evaluation questions were selected (Sect. 4.1):**
   - Expanded Sect. 4.1 (*Corpus and question selection*) to specify the selection criteria for the 20 publicly available industrial datasheets/manuals (multi-column tables, merged cells, footnotes, diagrams, procedures) and the 50 bilingual engineering questions covering 8 query categories.
6. **Explain practical advantages of scope-aware expansion despite higher tokens than prev/next in Table 5 (`tab:e2`):**
   - Clarified in Sect. 4.2 (*E2 Graph expansion*) that `prev/next` only traverses $\pm 1$ linear reading-order steps and fails whenever qualifying section headers, sibling specs, or figure text sit non-adjacently within the same heading scope, whereas scope-aware expansion preserves access to in-scope structure while saving 34–62% tokens and 3.5–8.6× latency over unrestricted structural expansion.
7. **Clarify conditions where full Evidence Pods are beneficial despite higher tokens in Table 7 (`tab:e1`):**
   - Clarified in Sect. 4.2 (*E1 Evidence format*) that full Evidence Pods are specifically designed for multi-column/multi-level tables with merged cells, cross-region footnote conditions, and multi-document comparisons where flat row-wise text loses column/header bindings and source provenance.

---

## Review #3

1. **Held-out version-grouped test set & stratified strict accuracy/evidence recall by question type:**
   - Added **Table 3 (`tab:bycat`)** in Sect. 4.2 reporting strict accuracy, answer accuracy, R@10, required-evidence recall, and citation recall stratified across all eight question categories (explicitly highlighting tables: 0.722 strict / 0.958 recall, footnote-dependent conditions: 0.455 strict / 0.795 recall, comparisons: 0.538 strict / 0.942 recall, and multi-document queries: 0.000 strict / 0.875 recall). We also explicitly incorporated a version-grouped held-out benchmark (200–300 questions keeping all versions of a document in the same partition, with two independent human graders) into Sect. 5 (*Limitations and future work*).
2. **Comparison against a conventional flat-chunk hybrid retrieval pipeline at fixed generator and token budget:**
   - Clarified in Sect. 4.2 and Sect. 5 that E1 currently isolates serialization format (flat text vs. pods) on fixed retrieved evidence, and prioritized a full end-to-end flat-chunk hybrid retrieval baseline under the same generator and evidence token budget for the held-out evaluation.
3. **Correct all typos and reduce paper length for conference format:**
   - Proofread the entire manuscript for typos, spelling, and reference consistency, and tightened prose and layout (moving the 17-question listing to the public repository and condensing redundant descriptions) to bring the camera-ready paper to **14 pages including references**, complying with Springer LNICST / EAI INISCOM page limits.
