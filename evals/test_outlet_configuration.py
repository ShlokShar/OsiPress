import json
from pathlib import Path

from shared.countries import outlet_native_name, outlet_position


def test_active_outlets_follow_spectrum_order():
    sources = json.loads(Path('cron/sources.json').read_text())
    assert [x['name'] for x in sources['Iran'].values()] == [
        'Shargh', 'Entekhab', 'Khabar Online', 'Hamshahri', 'Kayhan']
    assert [x['name'] for x in sources['Israel'].values()] == [
        'Haaretz', 'N12 (Channel 12)', 'Yedioth Ahronoth', 'Srugim']
    for country in sources.values():
        names = [entry['name'] for entry in country.values()]
        positions = [outlet_position(name, '') for name in names]
        assert positions == sorted(positions)
        assert all(outlet_native_name(name) != name for name in names)
    assert outlet_position('Srugim', '') == 5
