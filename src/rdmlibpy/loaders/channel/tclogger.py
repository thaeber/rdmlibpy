from typing import Any

from ...dataframes.dataframes_io import DataFrameReadCSVBase, ParseDatesType


class ChannelTCLoggerLoader(DataFrameReadCSVBase):
    name: str = 'channel.tclogger'
    version: str = '1'

    decimal: str = '.'
    separator: str = ';'
    parse_dates: ParseDatesType = ['timestamp']
    date_format: str = 'ISO8601'
    options: dict[str, Any] = dict(
        header='infer',
    )
