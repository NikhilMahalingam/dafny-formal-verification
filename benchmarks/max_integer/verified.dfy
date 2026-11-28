method MaxInteger(first: int, second: int) returns (larger: int)
  ensures larger >= first
  ensures larger >= second
  ensures larger == first || larger == second
{
  if first >= second {
    larger := first;
  } else {
    larger := second;
  }
}
