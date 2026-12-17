from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SIT_DATABASE = "oms3_sit_biz"
DEFAULT_PREFIX = "ATD"
Money = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=4)]
Count = Annotated[int, Field(strict=True, ge=1, le=100)]
Identifier = Annotated[str, Field(pattern=r"^[0-9]{1,20}$")]


class Address(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact: str | None = Field(default=None, max_length=2000)
    mobile: str | None = Field(default=None, max_length=500)
    telephone: str | None = Field(default=None, max_length=500)
    address: str | None = Field(default=None, max_length=4000)
    country_id: Identifier | None = None
    province_id: Identifier | None = None
    city_id: Identifier | None = None
    district_id: Identifier | None = None
    country_name: str | None = Field(default=None, max_length=100)
    province_name: str | None = Field(default=None, max_length=100)
    city_name: str | None = Field(default=None, max_length=100)
    district_name: str | None = Field(default=None, max_length=100)


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_id: Literal["sit_basic_order_v1"] = "sit_basic_order_v1"
    database: Literal["oms3_sit_biz"] = SIT_DATABASE
    prefix: str = Field(default=DEFAULT_PREFIX, pattern=r"^[A-Za-z][A-Za-z0-9_]{0,9}$")
    batch_key: str | None = Field(default=None, pattern=r"^[0-9a-f]{8}$")
    sku_count: Annotated[int, Field(strict=True, ge=1, le=20)] = 3
    order_count: Count = 5
    line_quantity: Annotated[int, Field(strict=True, ge=1, le=1000)] = 1
    stock_quantity: Annotated[int, Field(strict=True, ge=0, le=1_000_000)] = 100
    selling_price: Money = Decimal("10.00")
    sku_prices: list[Money] | None = Field(default=None, max_length=20)
    express_id: Identifier | None = None
    address: Address | None = None
    initial_values: dict[str, dict[str, int | str | bool | None]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def matching_prices(self):
        if self.sku_prices is not None and len(self.sku_prices) != self.sku_count:
            raise ValueError("sku_prices 条数必须等于 sku_count")
        if len(self.initial_values) > 20 or any(len(v) > 50 for v in self.initial_values.values()):
            raise ValueError("初始字段参数过多")
        return self

    def prices(self) -> list[Decimal]:
        return self.sku_prices if self.sku_prices is not None else [self.selling_price] * self.sku_count


class Column(BaseModel):
    name: str
    sql_type: str
    nullable: bool
    default: str | None = None
    key: str = ""
    extra: str = ""

    @property
    def required(self) -> bool:
        return not self.nullable and self.default is None and "auto_increment" not in self.extra


class TableSchema(BaseModel):
    table: str
    engine: str
    columns: dict[str, Column]
    indexes: list[dict] = Field(default_factory=list)

    @property
    def primary_key(self) -> str:
        names = [c.name for c in self.columns.values() if c.key == "PRI"]
        if len(names) != 1:
            raise ValueError(f"{self.table} 需要单列主键")
        return names[0]
