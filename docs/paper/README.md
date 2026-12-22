# White paper build

Requires `pdflatex` and `bibtex` (`/Library/TeX/texbin` on macOS).

    make -C docs/paper          # tables -> pdflatex -> bibtex -> pdflatex x2 => docs/paper/main.pdf
    make -C docs/paper clean

- Figures are read from `../../bench/figures/*_quick.pdf`; tables are copied from `../../bench/results/tables/` into
  `tables_fixed/` (a sed step fixes a broken unit escape in the E6/E8 tables).
- To refresh numbers: `make bench-quick` (or `make bench`), update the text values from `bench/results/E*.json`, rebuild.
- All results in the quick run are PRELIMINARY (see the paper, Section 6).
