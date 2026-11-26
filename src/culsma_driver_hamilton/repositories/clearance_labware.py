"""Apply the commissioned X96 clearance offset to definitions supplied by the station."""
from dataclasses import replace
from hashlib import sha256

from ..interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from ..models import MethodPreparationError

BASE = r'Cell Assays\ABg_96_VB_DWP_2200ul'
MOUNTED = r'Cell Assays\Culsma_TestA_X96_E3_clearance_r1'
# Hash both ends so a changed well geometry cannot inherit the commissioned offset.
SOURCES = {
    MOUNTED + '.ctr': (BASE + '.ctr', 'c71bae3965ca5ed45c4cb48065c5548ead32157934820703eb9f36a8026abe2a',
                       '78a7510ed5a28912b95353883b17f71f0aa7b5b19e8430da01c625215f6d2d01'),
    MOUNTED + '.rck': (BASE + '.rck', '70e6d3f355ad1ce8550e80dd41bac659a486f0c46fdbeeb26bedadba73b5a188',
                       'd6d0d7bba5e26ccd4bcffbffc65677070f27f1fbb1b18ff4618459ee5232a982'),
}


def mounted_definition(path, base):
    source, digest, expected = SOURCES[path]
    if sha256(base).hexdigest() != digest:
        raise MethodPreparationError('HAM_LAYOUT_DEFINITION_CHANGED', source)
    codec = HamiltonNativeArchiveInteractor()
    section, _ = codec.read_section(base, 8)
    fields = dict(section.fields)
    fields['Clearance'] = format(float(fields['Clearance']) + 4.5, 'g')
    if path.endswith('.rck'):
        fields['Cntr.1.file'] = MOUNTED + '.ctr'
        fields['Cntr.1.fileRel'] = r'.\Culsma_TestA_X96_E3_clearance_r1.ctr'
    result = codec.wrap(base[:8] + codec.write_section(replace(section, fields=tuple(fields.items()))))
    if sha256(result).hexdigest() != expected:
        raise MethodPreparationError('HAM_LAYOUT_DEFINITION_CHANGED', path)
    return result
