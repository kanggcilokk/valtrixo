"""API contracts for the Spot portfolio. Decimals travel as strings."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from valtrixo.api.schemas import DecimalStr

Coin = Annotated[str, Field(pattern=r"^[A-Za-z0-9]{1,20}$")]
NonNegative = Annotated[Decimal, Field(ge=0, max_digits=38)]
Positive = Annotated[Decimal, Field(gt=0, max_digits=38)]


class TransactionIn(BaseModel):
    """A BUY or SELL of a coin against USDT, or a DEPOSIT or WITHDRAW of USDT. ``fee_usdt`` is only needed to
    override the automatic USDT value of a fee paid in BNB or another third coin."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["BUY", "SELL", "DEPOSIT", "WITHDRAW"]
    asset: Coin = "USDT"
    quantity: Positive
    price: Positive | None = None
    fee: NonNegative = Decimal(0)
    fee_asset: Coin | None = None
    fee_usdt: NonNegative | None = None
    executed_at: AwareDatetime
    note: Annotated[str | None, Field(max_length=500)] = None
    # the PAPER trade this BUY follows, or whose position this SELL closes; null: no signal
    mode_trade_id: Annotated[int | None, Field(ge=1)] = None

    @field_validator("asset", "fee_asset")
    @classmethod
    def upper(cls, v: str | None) -> str | None:
        return v.upper() if v else v

    @model_validator(mode="after")
    def shape(self) -> TransactionIn:
        if self.kind in ("DEPOSIT", "WITHDRAW"):
            if self.asset != "USDT":
                raise ValueError("DEPOSIT dan WITHDRAW hanya untuk USDT")
            if self.price is not None:
                raise ValueError("DEPOSIT dan WITHDRAW tidak memakai harga")
            if self.fee > 0 and (self.fee_asset or "USDT") != "USDT":
                raise ValueError("fee DEPOSIT atau WITHDRAW harus dalam USDT")
            if self.mode_trade_id is not None:
                raise ValueError("DEPOSIT dan WITHDRAW tidak mengikuti sinyal")
        else:
            if self.asset == "USDT":
                raise ValueError("BUY dan SELL untuk koin lawan USDT, misalnya BTC")
            if self.price is None:
                raise ValueError("isi harga per unit dalam USDT")
        if self.fee == 0:
            self.fee_asset = None
            self.fee_usdt = None
        elif self.fee_asset is None:
            self.fee_asset = "USDT"
        return self


class ReverseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[str | None, Field(max_length=500)] = None


class AssetPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tracked: bool | None = None
    note: Annotated[str | None, Field(max_length=1000)] = None
    invalidation_price: Positive | None = None
    clear_invalidation: bool = False


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    action: Literal["create", "edit", "reverse"]
    at: datetime
    reason: str | None
    before: dict[str, Any] | None
    after: dict[str, Any]


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: Literal["BUY", "SELL", "DEPOSIT", "WITHDRAW"]
    asset: str
    quantity: DecimalStr
    price: DecimalStr | None
    total: DecimalStr | None = None  # quantity x price
    fee: DecimalStr
    fee_asset: str | None
    fee_usdt: DecimalStr | None
    fee_usdt_source: Literal["usdt", "coin", "auto", "manual"] | None
    executed_at: datetime
    note: str | None
    status: Literal["active", "reversed"]
    reversed_at: datetime | None
    reverse_reason: str | None
    mode_trade_id: int | None = None
    follows: str | None = None  # the mode of that signal, e.g. "spot_hours"
    created_at: datetime
    updated_at: datetime
    audit: list[AuditOut] = []


class TransactionListOut(BaseModel):
    transactions: list[TransactionOut]


class HoldingOut(BaseModel):
    asset: str
    tracked: bool
    quantity: DecimalStr
    avg_cost: DecimalStr | None
    cost: DecimalStr
    price: DecimalStr | None
    price_source: Literal["binance", "stored"] | None
    price_at: datetime | None
    market_value: DecimalStr | None
    unrealized_pnl: DecimalStr | None
    unrealized_pct: DecimalStr | None
    realized_pnl: DecimalStr
    fees_usdt: DecimalStr
    allocation_pct: DecimalStr | None
    buys: int
    sells: int
    first_at: datetime | None
    last_at: datetime | None
    note: str | None
    invalidation_price: DecimalStr | None


class PortfolioWarning(BaseModel):
    level: Literal["info", "warning"]
    message: str


class OverviewOut(BaseModel):
    as_of: datetime
    invested: DecimalStr
    market_value: DecimalStr
    usdt_balance: DecimalStr
    total_value: DecimalStr
    realized_pnl: DecimalStr
    unrealized_pnl: DecimalStr
    unrealized_pct: DecimalStr | None
    fees_usdt: DecimalStr
    deposited: DecimalStr
    withdrawn: DecimalStr
    usdt_allocation_pct: DecimalStr | None
    complete: bool
    holdings: list[HoldingOut]
    closed: list[HoldingOut]
    warnings: list[PortfolioWarning]


class AssetDetailOut(BaseModel):
    holding: HoldingOut
    transactions: list[TransactionOut]
