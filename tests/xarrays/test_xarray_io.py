import pandas as pd
import pint
import pint_xarray
import pytest
import xarray as xr
import xarray.testing
from omegaconf import OmegaConf

import rdmlibpy as rdm
from rdmlibpy.base import PlainProcessParam, ProcessNode
from rdmlibpy.process import DelegatedSource
from rdmlibpy.xarrays import XArrayFileCache
from rdmlibpy.xarrays.xarray_io import XArrayWriteCSV

_ = pint_xarray.unit_registry


def read_csv_header(path):
    lines = path.read_text(encoding='utf-8').splitlines()
    header = '\n'.join(line[2:] for line in lines if line.startswith('# '))
    return OmegaConf.to_container(OmegaConf.create(header))


class TestXArrayWriteCSV:
    def test_dataset_with_units_and_nested_attributes(self, tmp_path):
        source = xr.Dataset(
            {'temperature': ('x', [1.5, 2.5]), 'quality': ('x', [3, 4])},
            coords={'x': [10, 20], 'label': ('x', ['a', 'b'])},
            attrs={'details': {'items': ['one', {'value': 2}]}},
        )
        source['x'].attrs['description'] = 'position'
        source['label'].attrs['tags'] = ['first', 'second']
        source['temperature'].attrs['sensor'] = {'model': 'A'}
        source['quality'].attrs['description'] = 'quality'
        source = source.pint.quantify({'temperature': 'kelvin', 'x': 'meter'})
        original = source.copy(deep=True)
        path = tmp_path / 'nested' / 'data.csv'

        returned = XArrayWriteCSV(separator=';', decimal=',').run(
            source, path, float_format='%.1f'
        )

        assert returned is source
        xarray.testing.assert_identical(source, original)
        header = read_csv_header(path)
        assert header['attrs'] == {'details': {'items': ['one', {'value': 2}]}}
        assert header['coords']['x'] == {'description': 'position', 'units': 'meter'}
        assert header['coords']['label'] == {'tags': ['first', 'second']}
        assert header['data_vars']['temperature'] == {
            'sensor': {'model': 'A'},
            'units': 'kelvin',
        }
        assert header['data_vars']['quality'] == {'description': 'quality'}
        frame = pd.read_csv(path, comment='#', sep=';', decimal=',')
        pd.testing.assert_frame_equal(
            frame,
            pd.DataFrame(
                {
                    'x': [10, 20],
                    'temperature': [1.5, 2.5],
                    'quality': [3, 4],
                    'label': ['a', 'b'],
                }
            ),
            check_like=True,
        )

    @pytest.mark.parametrize('name', ['measurement', None])
    def test_dataarray(self, tmp_path, name):
        source = xr.DataArray(
            [1, 2],
            dims='x',
            coords={'x': ('x', [5, 6], {'nested': {'labels': ['a', 'b']}})},
            name=name,
            attrs={'info': {'values': [1, 2]}},
        )
        path = tmp_path / 'array.csv'

        assert XArrayWriteCSV().run(source, path) is source

        column = name if name is not None else 'unnamed'
        header = read_csv_header(path)
        assert header['coords']['x'] == {'nested': {'labels': ['a', 'b']}}
        assert header['data_vars'][column] == {'info': {'values': [1, 2]}}
        pd.testing.assert_frame_equal(
            pd.read_csv(path, comment='#'), pd.DataFrame({'x': [5, 6], column: [1, 2]})
        )

    def test_dataarray_name_matching_coordinate(self, tmp_path):
        source = xr.DataArray(
            [1, 2], dims='x', coords={'x': [5, 6]}, name='x', attrs={'kind': 'data'}
        )
        path = tmp_path / 'array.csv'

        XArrayWriteCSV().run(source, path)

        assert read_csv_header(path)['data_vars']['_x'] == {'kind': 'data'}
        pd.testing.assert_frame_equal(
            pd.read_csv(path, comment='#'), pd.DataFrame({'x': [5, 6], '_x': [1, 2]})
        )

    def test_quantified_multidimensional_dataarray(self, tmp_path):
        source = xr.DataArray(
            [[1.25, 2.5], [3.75, 4.0]],
            dims=('x', 'y'),
            coords={'x': [1, 2], 'y': [10, 20]},
            name='distance',
            attrs={'details': {'labels': ['a', 'b']}},
        ).pint.quantify('meter')
        original = source.copy(deep=True)
        path = tmp_path / 'array.csv'

        assert XArrayWriteCSV().run(source, path) is source

        xarray.testing.assert_identical(source, original)
        assert read_csv_header(path)['data_vars']['distance'] == {
            'details': {'labels': ['a', 'b']},
            'units': 'meter',
        }
        pd.testing.assert_frame_equal(
            pd.read_csv(path, comment='#'),
            pd.DataFrame(
                {
                    'x': [1, 1, 2, 2],
                    'y': [10, 20, 10, 20],
                    'distance': [1.25, 2.5, 3.75, 4.0],
                }
            ),
        )

    def test_runtime_csv_options_override_writer_settings(self, tmp_path):
        source = xr.Dataset({'value': ('x', [1.25, 2.5]), 'quality': ('x', [3, 4])})
        path = tmp_path / 'data.csv'

        XArrayWriteCSV(separator=';').run(
            source, path, sep='|', index=False, float_format='%.1f'
        )

        rows = [
            line for line in path.read_text().splitlines() if not line.startswith('#')
        ]
        assert rows == ['value|quality', '1.2|3', '2.5|4']

    @pytest.mark.parametrize(
        'source,expected',
        [
            (
                xr.Dataset({'value': 42}, coords={'label': 'sample'}),
                {'label': 'sample', 'value': 42},
            ),
            (xr.DataArray(42), {'unnamed': 42}),
        ],
    )
    def test_scalar_values(self, tmp_path, source, expected):
        path = tmp_path / 'scalar.csv'
        XArrayWriteCSV().run(source, path)
        assert pd.read_csv(path, comment='#').to_dict('records') == [expected]


class TestXArrayFileCache:
    def test_create(self):
        cache = XArrayFileCache()

        assert cache.name == 'xarray.cache'
        assert cache.version == '1'

    def test_write_to_cache(self, tmp_path):
        path = tmp_path / 'cache.nc'
        source = xr.Dataset(
            dict(
                A=('x', [1.1, 2.2, 3.3]),
                B=('x', ['aa', 'bb', 'cc']),
                C=(
                    'x',
                    pd.to_datetime(
                        [
                            '2024-01-16T10:05:28.537',
                            '2024-01-16T10:05:29.735',
                            '2024-01-16T10:05:30.935',
                        ],
                    ).astype('datetime64[us]'),
                ),
            ),
            coords=dict(x=[3, 4, 5]),
        )

        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={'filename': PlainProcessParam(value=str(path))},
        )

        # verify cache does not exists yet
        assert not path.exists()

        # write to cache
        returned = workflow.run()

        # check that workflow returned original data
        assert source is returned

        # check cache exists
        assert path.exists()

        # check written data
        source.attrs['pint:quantify'] = 0
        cached = xr.load_dataset(path)
        xarray.testing.assert_identical(source, cached)

    def test_write_to_cache_with_chunks(self, tmp_path):
        path = tmp_path / 'cache.nc'
        source = xr.Dataset(
            dict(
                A=('x', [1.1, 2.2, 3.3]),
                B=('x', ['aa', 'bb', 'cc']),
                C=(
                    'x',
                    pd.to_datetime(
                        [
                            '2024-01-16T10:05:28.537',
                            '2024-01-16T10:05:29.735',
                            '2024-01-16T10:05:30.935',
                        ],
                    ).astype('datetime64[us]'),
                ),
            ),
            coords=dict(x=[3, 4, 5]),
        )
        source = source.chunk(chunks='auto')

        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={'filename': PlainProcessParam(value=str(path))},
        )

        # verify cache does not exists yet
        assert not path.exists()

        # write to cache
        returned = workflow.run()

        # check that workflow returned original data
        assert source is returned

        # check cache exists
        assert path.exists()

        # check written data
        cached = xr.load_dataset(path)
        source.attrs['pint:quantify'] = 0
        xarray.testing.assert_identical(source, cached)

    def test_read_from_cache(self, tmp_path):
        path = tmp_path / 'cache.nc'
        source = xr.Dataset(
            dict(
                A=('x', [1.1, 2.2, 3.3]),
                B=('x', ['aa', 'bb', 'cc']),
                C=(
                    'x',
                    pd.to_datetime(
                        [
                            '2024-01-16T10:05:28.537',
                            '2024-01-16T10:05:29.735',
                            '2024-01-16T10:05:30.935',
                        ]
                    ),
                ),
            ),
            coords=dict(x=[3, 4, 5]),
        )
        source.to_netcdf(path)

        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={'filename': PlainProcessParam(value=str(path))},
        )

        cached = workflow.run()

        # check that returned data is a different object instance
        assert source is not cached

        # check data integrity
        xarray.testing.assert_identical(source, cached)

    def test_rebuild_cache(self, tmp_path):
        path = tmp_path / 'cache.nc'
        source = xr.Dataset(
            dict(
                A=('x', [1.1, 2.2, 3.3]),
                B=('x', ['aa', 'bb', 'cc']),
                C=(
                    'x',
                    pd.to_datetime(
                        [
                            '2024-01-16T10:05:28.537',
                            '2024-01-16T10:05:29.735',
                            '2024-01-16T10:05:30.935',
                        ]
                    ),
                ),
            ),
            coords=dict(x=[3, 4, 5]),
        )
        source.to_netcdf(path)

        source['D'] = ['R1', 'R2', 'R3']
        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={
                'filename': PlainProcessParam(value=str(path)),
                'rebuild': PlainProcessParam(value=True),
            },
        )

        cached = workflow.run()

        # check that returned data is the original object instance
        assert source is cached

        # check data integrity
        xarray.testing.assert_identical(source, cached)

    def test_dataset_with_datetime_index(self, tmp_path):
        path = tmp_path / 'cache.nc'
        source = xr.Dataset(
            dict(
                A=('t', [1.1, 2.2, 3.3]),
                B=('t', ['aa', 'bb', 'cc']),
            ),
            coords=dict(
                t=pd.to_datetime(
                    [
                        '2024-01-16T10:05:28.537',
                        '2024-01-16T10:05:29.735',
                        '2024-01-16T10:05:30.935',
                    ]
                )
            ),
        )

        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={
                'filename': PlainProcessParam(value=str(path)),
            },
        )

        # create cache
        assert not path.exists()
        cached = workflow.run()

        # modify dataframe and load from cache
        original_source = source.copy(deep=True)
        source['E'] = [1, 2, 3]
        cached = workflow.run()

        # check returned data is a different object instance
        assert source is not cached

        # check data integrity
        xarray.testing.assert_identical(original_source, cached)

    def test_dataset_with_datetime_index_and_chunked_array(self, tmp_path):
        path = tmp_path / 'cache.nc'
        source = xr.Dataset(
            dict(
                A=('t', [1.1, 2.2, 3.3]),
                B=('t', ['aa', 'bb', 'cc']),
            ),
            coords=dict(
                t=pd.to_datetime(
                    [
                        '2024-01-16T10:05:28.537',
                        '2024-01-16T10:05:29.735',
                        '2024-01-16T10:05:30.935',
                    ]
                )
            ),
        )
        source = source.chunk(chunks='auto')

        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={
                'filename': PlainProcessParam(value=str(path)),
            },
        )

        # create cache
        assert not path.exists()
        cached = workflow.run()

        # modify dataframe and load from cache
        original_source = source.copy(deep=True)
        source['E'] = [1, 2, 3]
        cached = workflow.run()

        # check returned data is a different object instance
        assert source is not cached

        # check data integrity
        xarray.testing.assert_identical(original_source, cached)

    def test_dataframe_with_units(self, tmp_path):
        path = tmp_path / 'cache.nc'
        source = xr.Dataset(
            dict(
                A=('x', [1.1, 2.2, 3.3]),
                B=('x', ['aa', 'bb', 'cc']),
                C=(
                    'x',
                    pd.to_datetime(
                        [
                            '2024-01-16T10:05:28.537',
                            '2024-01-16T10:05:29.735',
                            '2024-01-16T10:05:30.935',
                        ]
                    ),
                ),
            ),
            coords=dict(x=[3, 4, 5]),
        )
        source = source.pint.quantify(x='s', A='m')
        original = source.copy(deep=True)

        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={
                'filename': PlainProcessParam(value=str(path)),
            },
        )

        # create cache
        assert not path.exists()
        cached = workflow.run()

        # modify dataframe and load from cache
        source['E'] = [1, 2, 3]
        cached = workflow.run()

        # check returned data is a different object instance
        assert source is not cached

        # check data integrity
        xarray.testing.assert_identical(original, cached)

        # check units
        assert cached.A.pint.units == pint.Unit('m')
        assert cached.B.pint.units is None
        assert cached.C.pint.units is None
        if pint_xarray.__version__ <= '0.5':
            assert pint.Unit(cached.x.attrs['units']) == pint.Unit('s')
        else:
            assert cached.x.pint.units == pint.Unit('s')

    def test_preserve_attrs(self, tmp_path):
        path = tmp_path / 'cache.h5'
        source = xr.Dataset(
            dict(
                A=('x', [1.1, 2.2, 3.3]),
                B=('x', ['aa', 'bb', 'cc']),
                C=(
                    'x',
                    pd.to_datetime(
                        [
                            '2024-01-16T10:05:28.537',
                            '2024-01-16T10:05:29.735',
                            '2024-01-16T10:05:30.935',
                        ]
                    ),
                ),
            ),
            coords=dict(x=[3, 4, 5]),
        )
        source = source.pint.quantify(x='s', A='m')
        source.attrs.update(
            {
                'date': '2024-04-26',
                'inlet.flow_rate': '1.0L/min',
                'inlet.scale': 2.0,
            }
        )

        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={
                'filename': PlainProcessParam(value=str(path)),
            },
        )

        # create cache
        assert not path.exists()
        workflow.run()

        # load cached version (by running process again)
        cached = workflow.run()
        assert cached is not source

        # check data integrity
        xarray.testing.assert_identical(source, cached)

        # assert content
        assert source.attrs == cached.attrs

    def test_preserve_attrs_on_variables(self, tmp_path):
        path = tmp_path / 'cache.h5'
        source = xr.Dataset(
            dict(
                A=('x', [1.1, 2.2, 3.3], {'a_type': 'float'}),
                B=('x', ['aa', 'bb', 'cc'], {'´b_type': 'string'}),
                C=(
                    'x',
                    pd.to_datetime(
                        [
                            '2024-01-16T10:05:28.537',
                            '2024-01-16T10:05:29.735',
                            '2024-01-16T10:05:30.935',
                        ]
                    ),
                    {'c_type': 'time'},
                ),
            ),
            coords=dict(x=('x', [3, 4, 5], {'x_type': 'int'})),
        )
        source = source.pint.quantify(x='s', A='m')
        source.attrs.update(
            {
                'date': '2024-04-26',
                'inlet.flow_rate': '1.0L/min',
                'inlet.scale': 2.0,
            }
        )

        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={
                'filename': PlainProcessParam(value=str(path)),
            },
        )

        # create cache
        assert not path.exists()
        workflow.run()

        # load cached version (by running process again)
        cached = workflow.run()
        assert cached is not source

        # check data integrity
        xarray.testing.assert_identical(source, cached)

        # assert content
        assert source.attrs == cached.attrs

    def test_avoid_pint_quantify_on_load_if_no_pint_units_present(self, tmp_path):
        path = tmp_path / 'cache.h5'
        source = xr.Dataset(
            dict(
                A=('x', [1.1, 2.2, 3.3], {'a_type': 'float', 'units': 'm'}),
                B=('x', ['aa', 'bb', 'cc'], {'b_type': 'string'}),
                C=(
                    'x',
                    pd.to_datetime(
                        [
                            '2024-01-16T10:05:28.537',
                            '2024-01-16T10:05:29.735',
                            '2024-01-16T10:05:30.935',
                        ]
                    ),
                    {'c_type': 'time'},
                ),
            ),
            coords=dict(x=('x', [3, 4, 5], {'x_type': 'int', 'units': 's'})),
        )
        source.attrs.update(
            {
                'date': '2024-04-26',
                'inlet.flow_rate': '1.0L/min',
                'inlet.scale': 2.0,
            }
        )

        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={
                'filename': PlainProcessParam(value=str(path)),
            },
        )

        # create cache
        assert not path.exists()
        workflow.run()

        # load cached version (by running process again)
        cached = workflow.run()
        assert cached is not source

        # check data integrity
        xarray.testing.assert_identical(source, cached)

        # assert content
        assert source.attrs == cached.attrs

    def test_preserve_nested_dicts_in_attrs(self, tmp_path):
        path = tmp_path / 'cache.h5'
        source = xr.Dataset(
            dict(
                A=(
                    'x',
                    [1.1, 2.2, 3.3],
                    {
                        'a': '2024-04-26',
                        'b': {
                            'c': 1,
                            'd': 2.0,
                        },
                    },
                ),
                B=('x', ['aa', 'bb', 'cc']),
                C=(
                    'x',
                    pd.to_datetime(
                        [
                            '2024-01-16T10:05:28.537',
                            '2024-01-16T10:05:29.735',
                            '2024-01-16T10:05:30.935',
                        ]
                    ),
                ),
            ),
            coords=dict(
                x=(
                    'x',
                    [3, 4, 5],
                    {
                        'a': '2024-04-26',
                        'b': {
                            'c': 1,
                            'd': 2.0,
                        },
                    },
                )
            ),
        )
        source = source.pint.quantify(x='s', A='m')
        source.attrs.update(
            {
                'date': '2024-04-26',
                'inlet': {
                    'flow_rate': '1.0L/min',
                    'scale': 2.0,
                },
            }
        )

        workflow = ProcessNode(
            parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
            runner=XArrayFileCache(),
            params={
                'filename': PlainProcessParam(value=str(path)),
            },
        )

        # create cache
        assert not path.exists()
        workflow.run()

        # load cached version (by running process again)
        cached = workflow.run()
        assert cached is not source

        # check data integrity
        xarray.testing.assert_identical(source, cached)

        # assert content
        assert source.attrs == cached.attrs

    class TestDataArray:
        def test_cache_data_array(self, tmp_path):
            path = tmp_path / 'cache.h5'
            source = xr.DataArray(
                [1.1, 2.2, 3.3],
                coords=dict(x=[3, 4, 5]),
                name='A',
            )
            source = source.pint.quantify(x='s', A='m')
            source.attrs.update(
                {
                    'date': '2024-04-26',
                    'inlet.flow_rate': '1.0L/min',
                    'inlet.scale': 2.0,
                }
            )

            workflow = ProcessNode(
                parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
                runner=XArrayFileCache(data_structure='DataArray'),
                params={
                    'filename': PlainProcessParam(value=str(path)),
                },
            )

            # create cache
            assert not path.exists()
            workflow.run()

            # load cached version (by running process again)
            cached = workflow.run()
            assert cached is not source

            # check data integrity
            xarray.testing.assert_identical(source, cached)

            # assert content
            assert source.attrs == cached.attrs

            # assert name
            assert source.name == cached.name

        def test_cache_unnamed_data_array(self, tmp_path):
            path = tmp_path / 'cache.h5'
            source = xr.DataArray(
                [1.1, 2.2, 3.3],
                coords=dict(x=[3, 4, 5]),
            )
            source = source.pint.quantify(x='s', A='m')
            source.attrs.update(
                {
                    'date': '2024-04-26',
                    'inlet.flow_rate': '1.0L/min',
                    'inlet.scale': 2.0,
                }
            )

            workflow = ProcessNode(
                parent=ProcessNode(runner=DelegatedSource(delegate=lambda: source)),
                runner=XArrayFileCache(data_structure='DataArray'),
                params={
                    'filename': PlainProcessParam(value=str(path)),
                },
            )

            # create cache
            assert not path.exists()
            workflow.run()

            # load cached version (by running process again)
            cached = workflow.run()
            assert cached is not source

            # check data integrity
            xarray.testing.assert_identical(source, cached)

            # assert content
            assert source.attrs == cached.attrs

            # assert name
            assert source.name == cached.name

    class TestDataTree:
        def test_cache_datatree(self, tmp_path):
            path = tmp_path / 'cache.h5'
            source = xr.DataTree.from_dict(
                {
                    './': xr.Dataset(
                        {
                            'A': ('x', [1.1, 2.2, 3.3]),
                            'B': ('x', [1, 2, 3]),
                            'C': ('x', ['a', 'b', 'c']),
                        },
                        coords=dict(x=[3, 4, 5]),
                        attrs={
                            'date': '2024-04-26',
                            'inlet.flow_rate': '1.0L/min',
                            'inlet.scale': 2.0,
                        },
                    ),
                    './error': xr.Dataset(
                        {
                            'A': ('x', [0.1, 0.2, 0.3]),
                            'B': ('x', [0.01, 0.02, 0.03]),
                        },
                        coords=dict(x=[3, 4, 5]),
                        attrs={
                            'date': '2024-04-26',
                            'inlet.flow_rate': '1.0L/min',
                            'inlet.scale': 2.0,
                        },
                    ),
                }
            )

            # source = source.pint.quantify(x='s', A='m')

            workflow = rdm.Workflow.create(
                [
                    rdm.DelegatedSource(delegate=lambda: source),
                    (
                        rdm.xarrays.XArrayFileCache(data_structure='DataTree'),
                        dict(filename=str(path)),
                    ),
                ]
            )

            # create cache
            assert not path.exists()
            workflow.run()

            # load cached version (by running process again)
            cached = workflow.run()
            assert cached is not source

            # check data integrity
            xarray.testing.assert_identical(source, cached)

            # assert content
            assert source.attrs == cached.attrs

            # assert name
            assert source.name == cached.name

        def test_cache_datatree_with_units(self, tmp_path):
            path = tmp_path / 'cache.h5'
            source = xr.DataTree.from_dict(
                {
                    './': xr.Dataset(
                        {
                            'A': ('x', [1.1, 2.2, 3.3]),
                            'B': ('x', [1, 2, 3]),
                            'C': ('x', ['a', 'b', 'c']),
                        },
                        coords=dict(x=[3, 4, 5]),
                        attrs={
                            'date': '2024-04-26',
                            'inlet.flow_rate': '1.0L/min',
                            'inlet.scale': 2.0,
                        },
                    ).pint.quantify(x='s', A='m'),
                    './error': xr.Dataset(
                        {
                            'A': ('x', [0.1, 0.2, 0.3]),
                            'B': ('x', [0.01, 0.02, 0.03]),
                        },
                        coords=dict(x=[3, 4, 5]),
                        attrs={
                            'date': '2024-04-26',
                            'inlet.flow_rate': '1.0L/min',
                            'inlet.scale': 2.0,
                        },
                    ).pint.quantify(x='s', A='m', B='ppm'),
                }
            )

            # source = source.pint.quantify(x='s', A='m')

            workflow = rdm.Workflow.create(
                [
                    rdm.DelegatedSource(delegate=lambda: source),
                    (
                        rdm.xarrays.XArrayFileCache(data_structure='DataTree'),
                        dict(filename=str(path)),
                    ),
                ]
            )

            # create cache
            assert not path.exists()
            workflow.run()

            # load cached version (by running process again)
            cached = workflow.run()
            assert cached is not source

            # check data integrity
            xarray.testing.assert_identical(source, cached)

            # assert content
            assert source.attrs == cached.attrs

            # assert name
            assert source.name == cached.name
