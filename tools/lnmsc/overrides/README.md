# overrides

MIB sources here win over the LibreNMS tree for every vendor. The module name is
read from the file's `DEFINITIONS ::= BEGIN` line, not the file name.

- `RFC-1212` — LibreNMS's copy comments out the OBJECT-TYPE macro and leaves an
  empty module body, which pysmi's grammar rejects. It is imported by ~430 MIBs,
  so every SMIv1 module failed as "unprocessed". pysnmp ships RFC-1212 itself;
  this copy only has to parse.
