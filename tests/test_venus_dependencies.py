from culsma_driver_hamilton.venus.dependencies import file_dependencies, inventory


def test_reads_native_includes_and_com_without_creating_devices():
    source = b'// #include "Unused.hsl"\n/* obj.CreateObject("Ignored",1); */\n#include "Device.hsl"\nobj.CreateObject("Site.Device",1);'
    assert file_dependencies(source) == (('Device.hsl',), ('Site.Device',))


def test_recursive_inventory_reports_missing_file_and_terminates_cycles(tmp_path):
    lib = tmp_path / 'Library'
    lib.mkdir()
    method = tmp_path / 'method.hsl'
    method.write_text('#include "Device.hsl"')
    device = lib / 'Device.hsl'
    device.write_text('#include "Device.hsl"\n#include "Missing.hsl"')
    result = inventory(method, lib)
    assert len(result['files']) == 2
    assert result['missing'] == [{'from': str(device), 'include': 'Missing.hsl'}]
