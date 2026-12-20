# Culsma OS / driver documentation

Before architecture or behavior changes, read
`/Users/yangchen/CulsmaProjects/culsma-design/architecture/automation/README.md`
and its `behavior-contract.md`, then the relevant current topic and source.
Maintain all design documents in that workspace. Keep operation instructions,
tests and execution evidence with this repository. Historical archive text and
old task-specific scope are not current product requirements.

Do not promote sample identities, simulation-only task authorization or temporary
implementation gaps into permanent product restrictions. For a new binding or
rejection, state its evidence and scope and test a legal variation that must still
work. Execution mode, permission, instrument capability and verification status
are separate concerns. Update the owning current contract and retire conflicting
text when behavior changes; do not merely append a contradictory paragraph.

## Naming

Follow `culsma-design/architecture/naming.md`. Use nouns for classes and verbs
for methods. Distinguish reads, calculations and writes. Read names at the call
site. Prefer two words, add a third for clarity and review longer names.
Preserve domain terms and public contracts.
