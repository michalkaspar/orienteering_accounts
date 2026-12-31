from django.test import SimpleTestCase

from orienteering_accounts.transport.notes import parse_note


class ParseNoteTestCase(SimpleTestCase):

    def test_who_wants_transport(self):
        """The notes are written the way the members really write them."""
        for wants, notes in {
            True: (
                'bus ano, ubytování ano', 'BUS ANO AUTO NE', 'Bus ano Ubytování ano', 'bus ano, ubytko ano', 'Vše ano', 'BUS', 'ano',
                'Bus ANO, ubytování ANO, jídlo ANO', 'Doprava prosím pouze na ubytko', 'Společná doprava, ubytování ano', 'bus/auto',
                'BUS ANO, ubyt. tělocvična', 'jen na ubytování', 'z Brna do Brna', 'ze Zlína do Brna', 'společná', 'BUS z KM',
                'jede autobusem', 'AUTO +8', 'doprava: ano',
            ),
            False: (
                'BUS NE', 'bus ne, ubytování ano', 'ne', 'vlastní', 'vlastní doprava', 'Doprava vlastní, ubytování ano',
                'doprava NE', 'jedu vlastním autem', 'po vlastní ose', 'Auto s taťou',
            ),
            None: ('', None, '-', 'ubytování ano', 'jídlo bez laktózy', 'chci startovat brzy'),
        }.items():
            for note in notes:
                with self.subTest(note=note):
                    self.assertIs(parse_note(note).wants_transport, wants)

    def test_who_can_drive(self):
        for note, seats in {
            'AUTO +8': 9, 'auto+3': 4, 'bus/auto': 5, 'auto ano': 5, 'Bus ano, můžu vzít auto': 5, 'auto 4 místa': 5, 'mohu řídit dodávku': 9,
            'můžu vzít auto nebo řídit': 5, 'vlastní auto, 3 volná místa': 4, 'AUTO': 5, 'auto, volná místa: 2': 3,
        }.items():
            with self.subTest(note=note):
                parsed = parse_note(note)
                self.assertTrue(parsed.can_drive)
                self.assertEqual(parsed.seats, seats)

    def test_who_cannot_drive(self):
        for note in (
            'BUS ANO AUTO NE', 'bus ano', 'jede autobusem', 'autobus ano', 'vlastní auto', 'jedu vlastním autem', 'nemám auto',
            'nemůžu vzít auto', 'bus ano, bez auta', 'auto: ne', '', None,
        ):
            with self.subTest(note=note):
                self.assertFalse(parse_note(note).can_drive)
