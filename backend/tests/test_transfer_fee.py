import pytest

from app.clients.solana_rpc import TransferFee, parse_transfer_fee
from app.core import risk
from app.core.exit_model import Pool, pool_output_usd
from app.core.pools import USDC, BuiltPool
from app.services.liquidity import with_transfer_fee


def mint_info(newer_bps, newer_epoch, older_bps=0, authority="Auth111"):
    return {"extensions": [
        {"extension": "metadataPointer", "state": {}},
        {"extension": "transferFeeConfig", "state": {
            "newerTransferFee": {"epoch": newer_epoch, "maximumFee": 10**18, "transferFeeBasisPoints": newer_bps},
            "olderTransferFee": {"epoch": 0, "maximumFee": 10**18, "transferFeeBasisPoints": older_bps},
            "transferFeeConfigAuthority": authority,
        }},
    ]}


def test_newer_fee_applies_from_its_epoch():
    assert parse_transfer_fee(mint_info(300, 1050), epoch=1110) == TransferFee(300, True)
    assert parse_transfer_fee(mint_info(300, 1200, older_bps=100), epoch=1110).bps == 100  # scheduled, not yet live


def test_plain_mint_has_no_fee():
    assert parse_transfer_fee({}, epoch=1) == TransferFee(0, False)
    assert parse_transfer_fee(mint_info(100, 0, authority=None), epoch=1).adjustable is False


def test_transfer_fee_compounds_with_pool_fee():
    pool = BuiltPool(Pool("p", "raydium", 1_000_000, 100_000, 1.0, 0.0025), "dex default", USDC)
    (charged,) = with_transfer_fee([pool], TransferFee(300, False))
    assert charged.pool.fee == pytest.approx(1 - 0.9975 * 0.97)
    assert "3% transfer fee" in charged.fee_source
    # A tiny sell loses both fees.
    assert pool_output_usd(charged.pool, 1) == pytest.approx(0.1 * 0.9975 * 0.97, rel=1e-4)
    assert with_transfer_fee([pool], TransferFee(0, False)) == [pool]
    assert with_transfer_fee([pool], None) == [pool]


@pytest.mark.parametrize("bps, severity, status", [(300, "medium", "flagged"), (50, "info", "ok"), (0, None, "ok")])
def test_transfer_fee_flag(bps, severity, status):
    report = risk.RiskReport()
    risk.transfer_fee_flags(bps, True, report)
    assert report.checks["transfer_fee"] == status
    assert [f.severity for f in report.flags] == ([severity] if severity else [])


def test_unknown_transfer_fee_is_unavailable_not_passed():
    report = risk.RiskReport()
    risk.transfer_fee_flags(None, False, report)
    assert report.checks["transfer_fee"] == "unavailable" and not report.flags
