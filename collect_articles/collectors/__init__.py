import os

from .f6 import F6Collector
from .rapid7_live import Rapid7LiveCollector
from .welive_live import WeLiveSecurityLiveCollector
from .fortinet_live import FortinetLiveCollector
from .cyble_live import CybleLiveCollector
from .cyble_threat_actor_live import CybleThreatActorLiveCollector
from .trellix_live import TrellixLiveCollector
from .symantec_live import SymantecLiveCollector
from .checkpoint_live import CheckPointLiveCollector
from .asec_live import AsecliveCollector
from .thedfir_live import TheDfirReportLiveCollector
from .ptsecurity_live import PTSecurityLiveCollector
from .securelist_live import SecurelistLiveCollector
from .bizone_live import BizoneLiveCollector
from .rt_solar_live import RtSolarLiveCollector
from .trendmicro_live import TrendMicroLiveCollector
from .threatfabric_live import ThreatFabricLiveCollector
from .huntio_live import HuntIoLiveCollector
from .esentire_live import EsentireLiveCollector

# Список активных коллекторов
ALL_COLLECTORS = [
    F6Collector(),                     #забанили меня, но открывается с VPN
    Rapid7LiveCollector(),             #не работает в РФ, сбор с VPN
    WeLiveSecurityLiveCollector(),
    FortinetLiveCollector(),
    CybleLiveCollector(),               #долго грузит сайт без VPN
    CybleThreatActorLiveCollector(),    #долго грузит сайт без VPN
    TrellixLiveCollector(),             #долго грузит сайт без VPN
    SymantecLiveCollector(),            #по несколько раз тыкать на кнопку прогрузки - расширить таймауты
    CheckPointLiveCollector(),
    AsecliveCollector(),
    TheDfirReportLiveCollector(),
    PTSecurityLiveCollector(),
    SecurelistLiveCollector(),
    BizoneLiveCollector(),
    RtSolarLiveCollector(),
    TrendMicroLiveCollector(),
    ThreatFabricLiveCollector(),
    HuntIoLiveCollector(),
    EsentireLiveCollector(),
]
