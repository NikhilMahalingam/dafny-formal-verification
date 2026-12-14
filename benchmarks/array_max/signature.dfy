method ArrayMax(values: array<int>) returns (maximum: int)
  requires values.Length > 0
  ensures exists index :: 0 <= index < values.Length && values[index] == maximum
  ensures forall index :: 0 <= index < values.Length ==> values[index] <= maximum
