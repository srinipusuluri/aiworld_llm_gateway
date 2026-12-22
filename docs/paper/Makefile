# Build the white paper. Requires pdflatex and bibtex (TeX Live / MacTeX).
export PATH := /Library/TeX/texbin:$(PATH)
SRC := ../../bench/results/tables
TABS := $(wildcard $(SRC)/*.tex)

all: main.pdf

tables:
	mkdir -p tables_fixed
	for f in $(TABS); do \
	  sed -e 's/m\\textbackslash\\{\\}\\\$$/m\\$$/' -e 's/u\\textbackslash\\{\\}\\\$$/u\\$$/' $$f > tables_fixed/$$(basename $$f); \
	done

main.pdf: main.tex refs.bib tables
	pdflatex -interaction=nonstopmode main.tex
	bibtex main
	pdflatex -interaction=nonstopmode main.tex
	pdflatex -interaction=nonstopmode main.tex

clean:
	rm -f main.aux main.bbl main.blg main.log main.out main.toc

.PHONY: all tables clean
