import gzip,json,unittest
from unittest.mock import patch
import city_radio

class RadioTests(unittest.TestCase):
    def test_only_broadcaster_https_streams(self):
        self.assertTrue(city_radio.valid_stream('https://radiorecord.hostingradio.ru/rr_main64.aacp'))
        for value in ('http://radiorecord.ru/a','https://radiorecord.ru.evil.example/a','https://user:pass@radiorecord.ru/a','file:///x',None):
            self.assertFalse(city_radio.valid_stream(value))

    def test_official_gzip_directory_is_cached_and_filters_bad_hosts(self):
        payload={'result':{'stations':[{'id':1,'title':'Record','stream_64':'https://radiorecord.hostingradio.ru/rr_main64.aacp'},{'id':2,'title':'bad','stream_128':'https://evil.example/audio'}]}}
        with patch.dict(city_radio._cache,{'until':0,'stations':city_radio.FALLBACK}):
            with patch.object(city_radio,'urlopen') as open_:
                open_.return_value.__enter__.return_value.read.return_value=gzip.compress(json.dumps(payload).encode())
                rows=city_radio.stations();self.assertEqual(len(rows),1);self.assertEqual(rows[0]['name'],'Record')
                self.assertEqual(city_radio.stations(),rows);self.assertEqual(open_.call_count,1)

    def test_unavailable_directory_keeps_station_fallback(self):
        with patch.dict(city_radio._cache,{'until':0,'stations':city_radio.FALLBACK}):
            with patch.object(city_radio,'urlopen',side_effect=OSError('offline')):
                self.assertEqual(city_radio.stations(),city_radio.FALLBACK)
