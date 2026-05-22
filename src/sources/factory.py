"""
Factory de fuentes de ticks.
Crea instancias de TickSource segun la configuracion del servicio.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from src.sources.base import TickSource, TickSourceConfig

logger = logging.getLogger(__name__)


class TickSourceFactory:
    """
    Crea y retorna instancias de TickSource segun el source_id.
    Los parametros especificos de cada fuente se pasan como kwargs.
    """

    @staticmethod
    def create(source_id: str, symbols: list[str], **kwargs: Any) -> TickSource:
        """
        Crea una instancia de la fuente indicada por source_id.

        source_id valores validos:
            'csv'        →  CSVReplaySource
            'yfinance'   →  YFinanceSource
            'etrade_ar'  →  ETradeARSource  [VERIFICAR ETRADE-AR — Sprint 2]

        Raises ValueError si source_id no es reconocido.
        Raises ImportError si la dependencia de la fuente no esta instalada.
        """
        config = TickSourceConfig(source_id=source_id, symbols=symbols)

        if source_id == 'csv':
            return TickSourceFactory._create_csv(config, **kwargs)

        if source_id == 'yfinance':
            return TickSourceFactory._create_yfinance(config, **kwargs)

        if source_id == 'etrade_ar':
            return TickSourceFactory._create_etrade_ar(config, **kwargs)

        raise ValueError(
            f"source_id desconocido: '{source_id}'. "
            f"Valores validos: 'csv', 'yfinance', 'etrade_ar'."
        )

    # ── Constructores privados por fuente ─────────────────────────────────────

    @staticmethod
    def _create_csv(config: TickSourceConfig, **kwargs) -> TickSource:
        from src.sources.csv_replay import CSVReplaySource

        path = kwargs.get('path')
        if not path:
            raise ValueError("CSVReplaySource requiere el parametro 'path'")

        return CSVReplaySource(
            config=config,
            path=Path(path),
            speed=float(kwargs.get('speed', 0.0)),
            loop=bool(kwargs.get('loop', False)),
        )

    @staticmethod
    def _create_yfinance(config: TickSourceConfig, **kwargs) -> TickSource:
        from src.sources.yfinance_source import YFinanceSource

        return YFinanceSource(
            config=config,
            symbol_suffix=str(kwargs.get('symbol_suffix', '.BA')),
            request_delay_s=float(kwargs.get('request_delay_s', 1.0)),
        )

    @staticmethod
    def _create_etrade_ar(config: TickSourceConfig, **kwargs) -> TickSource:
        from src.sources.etrader_ar import ETradeARSource
        from src.sources.dde_bridge import DDEBridgeConfig

        bridge_config = DDEBridgeConfig(
            dde_server=str(kwargs.get('dde_server', 'veta_JavaDdeServer')),
            dde_topic=str(kwargs.get('dde_topic', 'MyTopic')),
            default_plazo=str(kwargs.get('default_plazo', '24hs')),
        )

        return ETradeARSource(
            config=config,
            bridge_config=bridge_config,
            plazos=dict(kwargs.get('plazos', {})),
        )



