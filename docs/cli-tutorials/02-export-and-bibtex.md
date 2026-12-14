# Tutorial 2: Export and BibTeX

This tutorial covers `adsfolio export` output formats and BibTeX workflows.

For references outside ADS, see [step 8](#8-references-outside-ads).

## 0) Start with `--help`

Before you run the examples, check the complete export options:

~~~bash
adsfolio export --help
~~~

Key export options:

| Option | Meaning | When to use |
| --- | --- | --- |
| `--format` | Export format (`bibtex`, `aastex`, `mnras`, `custom`, etc.) | Match your journal or manuscript toolchain |
| `--output` | Write result to file instead of stdout | Build or update `.bib` files directly |
| `--sort` | Sorting rule in export endpoint | Keep deterministic bibliography ordering |
| `--custom` | Custom ADS format string (used with `--format custom`) | Produce compact custom references/labels |
| `--journal` | Journal style (`ads`, `full`, `iso4`) | Select macro/full/ISO4 journal naming policy |

## 1) Export a single bibcode

```bash
adsfolio export '2024A&A...684A..80B'
```

The default format is `bibtex`.

## 2) Export multiple bibcodes

```bash
adsfolio export '2024A&A...684A..80B' '2021A&A...654A.113B'
```

## 3) Save to file

```bash
adsfolio export '2024A&A...684A..80B' '2021A&A...654A.113B' \
  --format bibtex \
  --output references.bib
```

## 4) Choose format and sort

```bash
adsfolio export '2024A&A...684A..80B' \
  --format aastex \
  --sort "first_author asc"
```

## 5) Custom export template

```bash
adsfolio export '2024A&A...684A..80B' \
  --format custom \
  --custom "%R %T"
```

## 6) Journal name style

```bash
# ADS macro style (default, e.g. \apj)
adsfolio export '2024A&A...684A..80B' --journal ads

# Full journal name
adsfolio export '2024A&A...684A..80B' --journal full

# ISO4 abbreviation (requires iso4 from adsfolio[full])
adsfolio export '2024A&A...684A..80B' --journal iso4
```

## 7) Typical flow from search to export

1. Run `adsfolio search` to find bibcodes.
2. Copy selected bibcodes.
3. Export them into a `.bib` file.

```bash
adsfolio search "author:Einstein" --rows 5
adsfolio export <bibcode1> <bibcode2> --output refs.bib
```

## 8) References outside ADS

### One PDF that ADS does not index

Give the PDF its DOI or arXiv ID. When ADS has no match, ADSfolio asks
Crossref and DataCite, then renames the PDF. No ADS token is necessary. The
catalog must already track the PDF. If it does not, run `adsfolio pdf identify`
on the library first.

```bash
adsfolio pdf refresh-ads ~/papers --identifier 10.5555/jex.2019.12.34 \
  --relative-path scan_0042.pdf
adsfolio pdf refresh-ads ~/papers --identifier arXiv:2401.12345 \
  --relative-path preprint.pdf
```

The command refuses an identifier that contradicts the PDF's own arXiv stamp or
metadata DOI. If the PDF states no such identifier, add `--confirm-identity`
after you check the paper yourself. See
[PDF identity checks](../gui.md#pdf-identity-checks).

To identify only some PDFs with the saved strategies, repeat `--file`:

```bash
adsfolio pdf identify ~/papers --file ~/papers/a.pdf --file ~/papers/b.pdf
```

### Citation keys

Each BibTeX export uses the saved key styles. The defaults are the bibcode for
ADS papers and the DOI for other papers.

```bash
# Show the styles.
adsfolio reference keys
# Use Google Scholar style keys, such as roe2019grain, for papers outside ADS.
adsfolio reference keys --other scholar
# Use a template for ADS papers.
adsfolio reference keys --ads template --template '{first_author_initials}{year}'
# Give papers outside ADS their own template.
adsfolio reference keys --other template --other-template '{first_author_surname}{year}'
```

`--template` sets the template for both groups. `--ads-template` and
`--other-template` set one group and win over `--template`.

The styles are `bibcode` (ADS papers only), `doi`, `template`, `scholar`, and
`manual`. Export stops when a paper has no key or shares a key. The command
lists those papers. Set a key for each one, then export again:

```bash
adsfolio reference set-key 12 Roe2019Grains
```

A key from `set-key`, or from imported BibTeX, always wins over the style.
Template and `scholar` keys contain ASCII characters only. For example,
"Muñoz, O." gives `MunozO`.

### Find old keys in a paper

A citation key can become old after you cite it. Two changes cause this:

- ADS publishes a preprint, and the paper gets a journal bibcode.
- You change the key style.

`reference check` finds these keys. It reads the `.aux` file of your paper.

1. Run LaTeX on the paper.
2. Run the check on the `.aux` file:

   ```bash
   adsfolio reference check main.aux
   ```

3. Replace each old key in your `.tex` files with the key after `->`.

Example output:

```text
33 cited keys: 28 current, 2 old, 3 not in the library.
Old keys (replace them in your .tex files):
  DoeJ_2023arXiv230112345D -> DoeJ_2024ApJ...960...12D
  HanušJ_2015Icar..256..101H -> HanusJ_2015Icar..256..101H
Keys not in the ADSfolio library (check them by hand):
  Smith2025Report
```

- The command compares each key with the current keys of your library.
- It finds the paper through the bibcode in the key. It also uses the old
  bibcodes that ADS keeps for each paper.
- It cannot match a key without a bibcode, for example a `scholar` key.
- It reads the `\citation` lines that BibTeX uses. It does not read biblatex
  `.aux` files.
- It does not change files, and it does not contact ADS.

### Books, theses, and Google Scholar citations

`adsfolio reference` keeps references that ADS does not index, such as a book,
a thesis, or a Google Scholar citation. It can export them together with
cataloged ADS documents in one bibliography. The commands use the same central
catalog as the desktop app. They do not contact ADS or need a token. For the
desktop steps, see [My paper is not on ADS](../local-references.md).

```bash
# Inspect parsed entries without saving references.
adsfolio reference import scholar.bib --preview

# Import BibTeX; the command prints each new local ID and citation key.
adsfolio reference import scholar.bib --source google-scholar

# Save a manual reference without a PDF.
adsfolio reference add --key Smith2025Report --type techreport \
  --field 'title=Observing log' --field 'author=Smith, A.' \
  --field 'year=2025' --field 'institution=Example Observatory'

# Inspect local IDs and complete metadata.
adsfolio reference list --json
```

Later commands use the IDs that `reference list` prints. Here `12` and `19` are
example local IDs, not ADS bibcodes or citation keys.

```bash
# Change one field; other fields remain intact.
adsfolio reference edit 12 --field 'title=Corrected observing log'

# Link an existing PDF without moving it.
adsfolio reference attach 12 /path/to/report.pdf

# Export ADS and external references together, in the requested order.
adsfolio reference export 12 19 -o manuscript.bib

# Export the entire local bibliography.
adsfolio reference export --all -o references.bib

# Get missing ADS entries first, then export. This needs an ADS token.
adsfolio reference export --all --fetch-ads -o references.bib
```

- Without `--fetch-ads`, the export works offline. An ADS paper without a
  saved ADS entry then uses its stored fields. A thesis then becomes
  `@article`.
- With `--fetch-ads`, the command gets each missing ADS entry once and saves
  it. If ADS fails, the command stops and does not change the output file.
- The command does not write an output file that already has the same text.
- The export leaves out `abstract` and `adsnote`, as the desktop export does.
  ADS abstracts can hold unbalanced braces, and BibTeX then skips the rest of
  the entry. Use `--leave-out ''` to keep every field.
- Omit `-o` to write BibTeX to standard output.
- `reference import -` reads BibTeX from standard input.
- `reference edit 12 --remove-field url` removes a field.
- An explicit `--key` changes a citation key. Then update your LaTeX citations
  yourself.

### Keep a BibTeX file up to date

`reference watch` keeps one `.bib` file of all local references up to date.
Save the file in the folder of your LaTeX project, for example a folder that
you sync with Overleaf.

```bash
adsfolio reference watch -o ~/paper/references.bib --fetch-ads
```

1. At start, the command exports all references, as `export --all` does.
2. Every 5 s, it checks the catalog for changes. `--interval` sets another
   number of seconds.
3. After a change, it exports all references again. Examples of changes: a
   new PDF in the catalog, new metadata, a new citation key, a new key style.
4. It writes the file only when the text differs. It replaces the old file in
   one step, so LaTeX never reads a partly written file.
5. Press **Ctrl+C** to stop the command.

The command watches the catalog, not a folder. The folder watcher of the app,
or `adsfolio pdf watch`, adds new PDFs to the catalog. Each check reads one
number from the catalog, so it uses almost no processor time. In one test, an
export of 3,905 references took about 2 s.

If a reference has no citation key, or two references share one, or the ADS
connection fails, the file keeps its old text. The command prints the problem.
It exports again only after the next catalog change. Fix a key with
`reference set-key`. This change starts a new export. After an ADS failure,
stop and start the command again.

For experiments, use a separate catalog:

```bash
adsfolio reference --catalog ./scratch.sqlite import scholar.bib
adsfolio reference --catalog ./scratch.sqlite export --all -o scratch.bib
```

`adsfolio pdf export` backs up file-oriented state. It does not restore local
reference identities, even when a reference has a PDF, and it does not include
standalone references. For a portable bibliography copy, use
`adsfolio reference export --all -o references.bib`.

## Next

Continue with [Tutorial 3: Library workflows](./03-library-workflows.md).
