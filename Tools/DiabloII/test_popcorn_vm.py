import unittest
from unittest.mock import Mock, patch
import PopcornVm as vm
import PopcornBaked as baked
from EffectEdit import Effect, EditError


class AssemblyTests(unittest.TestCase):
    def test_label(self):
        for label in ('bar@0', 'foo@2', 'foo@3'):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, 'line 1'):
                vm.assemble('call %s() (flag 00, tags )' % label, functions=['foo', 'foo', None])

    def test_round_trip(self):
        functions = ['foo', 'foo']
        source = ('call foo@1() (flag 00, tags )\n'
                  'p0:i1 = neg(p1:i1)\np2:i1 = add(p0:i1, p1:i1)\n'
                  'p0:f1 = lerp(p1:f1, p2:f1, p3:f1)')
        code = vm.encode(vm.assemble(source, functions=functions))
        listing = vm.listing(vm.decode(code), functions=functions)
        self.assertIn('foo@1', listing)
        self.assertEqual(code, vm.encode(vm.assemble(listing, functions=functions)))

    def test_arity(self):
        for expr in ('add(p1:i1, p2:i1, p3:i1)', 'logicFE(p1:i1, p2:i1, p3:i1)',
                     'lerp(p1:f1, p2:f1)', 'fn3_FA(p1:f1)'):
            with self.subTest(expr=expr), self.assertRaisesRegex(ValueError, 'line 2'):
                vm.assemble('# test\np0:i1 = ' + expr)

    def test_range(self):
        with self.assertRaisesRegex(ValueError, 'line 1'):
            vm.assemble('p0:i1 = add(i1(2147483648), p1:i1)', constants=[])

    def test_empty_vector(self):
        effect, script = Mock(), Mock()
        effect.layer.return_value = {'scripts': [script]}
        script.program.return_value = {'constants': [bytes(32)]}
        with self.assertRaises(EditError):
            Effect._edit_constant(effect, {'index': 0, 'value': []})
        script.assemble.assert_not_called()

    @patch.object(baked, 'load')
    def test_missing_program(self, load):
        obj = load.return_value.obj.return_value
        obj.cls_name = 'CCompilerBlobCache'
        obj.program.return_value = None
        with patch('builtins.open') as files, patch('builtins.print') as log:
            self.assertEqual(1, baked.main(['asm', 'file', '2', 'listing', '--out', 'output']))
            files.assert_not_called()
            self.assertIn('program', log.call_args[0][0])
        obj.assemble.assert_not_called()
