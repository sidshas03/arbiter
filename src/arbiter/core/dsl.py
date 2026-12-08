"""Arbiter DSL: a small typed language for authoring a knowledge program.

Grammar -> Lark (LALR) lexer/parser -> transformer emitting typed IR, with a
semantic pass that type-checks units, operators and dates. An LLM may *propose*
statements, but nothing enters the knowledge base except through this compiler,
so acceptance is deterministic and auditable rather than model-dependent.

A program has three statement kinds:

    concept customer_data aka consumer_records, personal_information ;

    authority eu_compliance overrides global_ops when jurisdiction = EU ;

    claim R1: retention_window of customer_data <= 90 days
        authority eu_compliance
        valid from 2024-01-01 to 2026-01-01
        when jurisdiction = EU
        except data_class = anonymized ;
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import cast

from lark import Lark, Transformer, v_args

from .errors import ParseError
from .ir import DATE_MAX, DATE_MIN, BiTemporal, Categorical, Claim, Condition, Op, Quantity

_GRAMMAR = r"""
start: statement+

statement: claim_stmt | authority_stmt | concept_stmt

concept_stmt: "concept" CNAME ("aka" CNAME ("," CNAME)*)? ";"
authority_stmt: "authority" CNAME "overrides" CNAME ("when" cond)? ";"

claim_stmt: "claim" CNAME ":" CNAME "of" CNAME OP value clause* ";"

value: NUMBER CNAME   -> quantity
     | CNAME          -> symbol

clause: "authority" CNAME                 -> c_authority
      | "valid" "from" DATE ("to" DATE)?  -> c_valid
      | "recorded" DATE ("to" DATE)?      -> c_recorded
      | "when" cond                       -> c_when
      | "except" cond                     -> c_except
      | "source" ESCAPED_STRING           -> c_source
      | "evidence" ESCAPED_STRING         -> c_evidence

cond: CNAME COND_OP valueset
valueset: CNAME                      -> single
        | "{" CNAME ("," CNAME)* "}" -> many

OP: "<=" | ">=" | "<" | ">" | "=" | "!="
COND_OP: "!=" | "=" | "in"
DATE: /\d{4}-\d{2}-\d{2}/

%import common.CNAME
%import common.NUMBER
%import common.ESCAPED_STRING
%import common.WS
%ignore WS
COMMENT: /#[^\n]*/
%ignore COMMENT
"""

_OP = {o.value: o for o in Op}


class DSLError(ParseError):
    pass


@dataclass
class Program:
    claims: list[Claim] = field(default_factory=list)
    overrides: list[tuple[str, str, dict[str, set[str]]]] = field(default_factory=list)
    concepts: list[tuple[str, list[str]]] = field(default_factory=list)


@v_args(inline=True)
class _ToIR(Transformer):
    def quantity(self, num, unit):
        try:
            return Quantity.of(float(num), str(unit))
        except ValueError as e:
            raise DSLError(str(e)) from e

    def symbol(self, name):
        return Categorical(str(name))

    def single(self, name):
        return (str(name),)

    def many(self, *names):
        return tuple(str(n) for n in names)

    def cond(self, key, cond_op, values):
        op = Op.NE if str(cond_op) == "!=" else Op.EQ
        return Condition(str(key), op, values)

    def c_authority(self, name):
        return ("authority", str(name))

    def c_valid(self, frm, to=None):
        return ("valid", (_d(frm), _d(to) if to is not None else DATE_MAX))

    def c_recorded(self, frm, to=None):
        return ("recorded", (_d(frm), _d(to) if to is not None else DATE_MAX))

    def c_when(self, c):
        return ("when", c)

    def c_except(self, c):
        return ("except", c)

    def c_source(self, s):
        return ("source", _unquote(s))

    def c_evidence(self, s):
        return ("evidence", _unquote(s))

    def concept_stmt(self, canonical, *aliases):
        return ("concept", (str(canonical), [str(a) for a in aliases]))

    def authority_stmt(self, higher, lower, cond=None):
        scope: dict[str, set[str]] = {}
        if cond is not None:
            if cond.op != Op.EQ:
                raise DSLError("authority scope supports only '=' / 'in' conditions")
            scope = {cond.key: set(cond.values)}
        return ("override", (str(higher), str(lower), scope))

    def claim_stmt(self, claim_id, attribute, entity, op, value, *clauses):
        authority = None
        valid = (DATE_MIN, DATE_MAX)
        recorded = (DATE_MIN, DATE_MAX)
        whens: list[Condition] = []
        excepts: list[Condition] = []
        source = evidence = ""
        for tag, payload in clauses:
            if tag == "authority":
                authority = payload
            elif tag == "valid":
                valid = payload
            elif tag == "recorded":
                recorded = payload
            elif tag == "when":
                whens.append(payload)
            elif tag == "except":
                excepts.append(payload)
            elif tag == "source":
                source = payload
            elif tag == "evidence":
                evidence = payload

        if authority is None:
            raise DSLError(f"claim {claim_id} has no authority; every claim must name one")
        if valid[0] >= valid[1]:
            raise DSLError(f"claim {claim_id} has empty valid interval {valid}")

        op_enum = _OP[str(op)]
        if isinstance(value, Categorical) and op_enum not in (Op.EQ, Op.NE):
            raise DSLError(f"claim {claim_id}: categorical value supports only = / !=")

        canonical = f"{attribute} of {entity} {op_enum.value} {value}"
        claim = Claim(
            claim_id=str(claim_id), entity=str(entity), attribute=str(attribute),
            op=op_enum, value=value, authority=authority,
            temporal=BiTemporal(valid[0], valid[1], recorded[0], recorded[1]),
            conditions=tuple(whens), exceptions=tuple(excepts),
            source=source, evidence=evidence or canonical, raw=canonical,
        )
        return ("claim", claim)

    def statement(self, inner):
        return inner

    def start(self, *statements):
        prog = Program()
        for tag, payload in statements:
            if tag == "claim":
                prog.claims.append(payload)
            elif tag == "override":
                prog.overrides.append(payload)
            elif tag == "concept":
                prog.concepts.append(payload)
        ids = [c.claim_id for c in prog.claims]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise DSLError(f"duplicate claim ids: {sorted(dupes)}")
        return prog


def _d(tok) -> date:
    return date.fromisoformat(str(tok))


def _unquote(s) -> str:
    return str(s)[1:-1]


_PARSER = Lark(_GRAMMAR, parser="lalr", transformer=_ToIR())


def parse(text: str) -> Program:
    # the LALR transformer returns a Program; Lark's static type is Tree
    return cast(Program, _PARSER.parse(text))
