# Karaoke Rounded

Derived from [Nunito](https://github.com/googlefonts/nunito), instantiated
at weight 900 (Black). The family and PostScript names and bold style flags
are adjusted so libass can select the bundled static face consistently.
Distributed under SIL Open Font License 1.1; see OFL.txt for attribution
and the complete licence. FontTools is used only when preparing this asset;
it is not an application dependency.

# Bundled montage fonts

This folder is also the `fontsdir` of project text in the montage
(`montage_project` burns ASS with it). Extra local fonts placed here are
picked up automatically without system installation, while only the fonts
referenced directly by application code are tracked in git and packaged in
releases:

| File | Family (libass name) | Source | Licence |
|---|---|---|---|
| Nunito-Black.ttf | Karaoke Rounded | [googlefonts/nunito](https://github.com/googlefonts/nunito) | OFL 1.1, OFL.txt |
| SpaceMono-Bold.ttf | Space Mono Bold | [google/fonts](https://github.com/google/fonts/tree/main/ofl/spacemono) | OFL 1.1, OFL-SpaceMono.txt |
