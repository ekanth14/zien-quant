(* Zien Quant pre-trade risk gate (shadow).

   An independent, strongly typed re-implementation of marketscope/risk_gate.py.
   It reads one plan per line as space-separated key=value pairs on stdin and
   writes one result line per plan. Python runs it beside its own gate and
   reports any divergence; this program never places or blocks an order itself.

   Build: ocamlfind-free, standard library only
     ocamlopt -O2 -o risk_gate risk_gate.ml      (or: dune build)                 *)

type input = {
  capital : float;
  risk_pct : float;
  entry : float;
  stop : float;
  target : float;
  atr : float;
  adv_value : float;
  max_position_pct : float;
  max_participation : float;
  open_positions : int;
  max_open : int;
  daily_loss_pct : float;
  daily_loss_limit : float;
  fee_per_side : float;
  min_rr : float;
}

type decision = Approve | Reject

type result = {
  decision : decision;
  qty : int;
  notional : float;
  risk_amount : float;
  rr : float;
  binding : string;
  reasons : string list;
  warnings : string list;
}

let defaults = {
  capital = 0.; risk_pct = 0.005; entry = 0.; stop = 0.; target = 0.; atr = 0.;
  adv_value = 0.; max_position_pct = 0.15; max_participation = 0.01;
  open_positions = 0; max_open = 5; daily_loss_pct = 0.; daily_loss_limit = 0.03;
  fee_per_side = 0.001; min_rr = 1.5;
}

exception Bad_input of string

let parse_line (line : string) : input =
  let set acc kv =
    match String.index_opt kv '=' with
    | None -> if kv = "" then acc else raise (Bad_input ("missing '=' in " ^ kv))
    | Some i ->
        let k = String.sub kv 0 i in
        let v = String.sub kv (i + 1) (String.length kv - i - 1) in
        let f () =
          match float_of_string_opt v with
          | Some x when Float.is_finite x -> x
          | _ -> raise (Bad_input ("not a finite number: " ^ k))
        in
        let n () =
          match int_of_string_opt v with
          | Some x -> x
          | None -> raise (Bad_input ("not an integer: " ^ k))
        in
        (match k with
         | "capital" -> { acc with capital = f () }
         | "risk_pct" -> { acc with risk_pct = f () }
         | "entry" -> { acc with entry = f () }
         | "stop" -> { acc with stop = f () }
         | "target" -> { acc with target = f () }
         | "atr" -> { acc with atr = f () }
         | "adv_value" -> { acc with adv_value = f () }
         | "max_position_pct" -> { acc with max_position_pct = f () }
         | "max_participation" -> { acc with max_participation = f () }
         | "open_positions" -> { acc with open_positions = n () }
         | "max_open" -> { acc with max_open = n () }
         | "daily_loss_pct" -> { acc with daily_loss_pct = f () }
         | "daily_loss_limit" -> { acc with daily_loss_limit = f () }
         | "fee_per_side" -> { acc with fee_per_side = f () }
         | "min_rr" -> { acc with min_rr = f () }
         | other -> raise (Bad_input ("unknown key " ^ other)))
  in
  List.fold_left set defaults (String.split_on_char ' ' (String.trim line))

(* Floor of a non-negative finite quotient as an int; anything else is 0. *)
let floor_qty (x : float) : int =
  if Float.is_finite x && x > 0. then int_of_float (Float.floor x) else 0

let evaluate (i : input) : result =
  let reasons = ref [] and warnings = ref [] in
  let reject code = reasons := code :: !reasons in
  let warn code = warnings := code :: !warnings in
  if i.capital <= 0. then reject "CAPITAL_NOT_POSITIVE";
  if i.entry <= 0. then reject "ENTRY_NOT_POSITIVE";
  if i.stop >= i.entry then reject "STOP_NOT_BELOW_ENTRY";
  if i.target <= i.entry then reject "TARGET_NOT_ABOVE_ENTRY";
  let risk_ps = i.entry -. i.stop in
  let fees_ps = i.entry *. i.fee_per_side *. 2. in
  let per_share = risk_ps +. fees_ps in
  if i.entry > 0. && i.stop < i.entry then begin
    let stop_pct = risk_ps /. i.entry in
    if stop_pct < 0.005 then reject "STOP_TOO_TIGHT";
    if stop_pct > 0.20 then reject "STOP_TOO_WIDE"
  end;
  let rr = if per_share > 0. then (i.target -. i.entry -. fees_ps) /. per_share else 0. in
  if rr < i.min_rr then reject "REWARD_RISK_BELOW_MIN";
  if i.open_positions >= i.max_open then reject "MAX_OPEN_POSITIONS";
  if i.daily_loss_pct >= i.daily_loss_limit then reject "DAILY_LOSS_LIMIT";
  if i.atr > 0. && risk_ps > 0. && risk_ps < 0.5 *. i.atr then warn "STOP_INSIDE_HALF_ATR";
  if i.adv_value <= 0. then warn "NO_LIQUIDITY_DATA";
  let q_risk = if per_share > 0. then floor_qty (i.capital *. i.risk_pct /. per_share) else 0 in
  let q_cap = if i.entry > 0. then floor_qty (i.capital *. i.max_position_pct /. i.entry) else 0 in
  let q_liq =
    if i.adv_value > 0. && i.entry > 0. then floor_qty (i.adv_value *. i.max_participation /. i.entry)
    else max_int
  in
  let qty, binding =
    List.fold_left
      (fun (bq, bn) (q, name) -> if q < bq then (q, name) else (bq, bn))
      (q_risk, "risk") [ (q_cap, "position_cap"); (q_liq, "liquidity") ]
  in
  if qty < 1 && !reasons = [] then reject "QUANTITY_BELOW_ONE";
  let reasons = List.rev !reasons and warnings = List.rev !warnings in
  let approved = reasons = [] in
  let qty = if approved then qty else 0 in
  {
    decision = (if approved then Approve else Reject);
    qty;
    notional = float_of_int qty *. i.entry;
    risk_amount = float_of_int qty *. per_share;
    rr;
    binding = (if approved then binding else "none");
    reasons;
    warnings;
  }

let render (r : result) : string =
  let codes = function [] -> "-" | l -> String.concat "," l in
  Printf.sprintf "decision=%s qty=%d notional=%.17g risk_amount=%.17g rr=%.17g binding=%s reasons=%s warnings=%s"
    (match r.decision with Approve -> "APPROVE" | Reject -> "REJECT")
    r.qty r.notional r.risk_amount r.rr r.binding (codes r.reasons) (codes r.warnings)

let () =
  try
    while true do
      let line = input_line stdin in
      if String.trim line <> "" then begin
        (match parse_line line with
         | i -> print_endline (render (evaluate i))
         | exception Bad_input msg -> print_endline ("error=" ^ String.map (fun c -> if c = ' ' then '_' else c) msg));
        flush stdout
      end
    done
  with End_of_file -> ()
