//! Parse external JSON without silently choosing one of two conflicting fields.
//!
//! This builds the value in a single pass, retaining serde_json's depth and
//! numeric limits. Keys are compared after JSON escapes have been decoded.

use std::fmt;

use serde::de::{self, Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::map::Entry;
use serde_json::{Map, Number, Value};

pub fn parse(bytes: &[u8]) -> serde_json::Result<Value> {
    serde_json::from_slice::<UniqueValue>(bytes).map(|value| value.0)
}

struct UniqueValue(Value);

impl<'de> Deserialize<'de> for UniqueValue {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct ValueVisitor;

        impl<'de> Visitor<'de> for ValueVisitor {
            type Value = UniqueValue;

            fn expecting(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
                formatter.write_str("JSON with unique object keys")
            }

            fn visit_bool<E: de::Error>(self, value: bool) -> Result<Self::Value, E> {
                Ok(UniqueValue(Value::Bool(value)))
            }

            fn visit_i64<E: de::Error>(self, value: i64) -> Result<Self::Value, E> {
                Ok(UniqueValue(Value::Number(value.into())))
            }

            fn visit_u64<E: de::Error>(self, value: u64) -> Result<Self::Value, E> {
                Ok(UniqueValue(Value::Number(value.into())))
            }

            fn visit_f64<E: de::Error>(self, value: f64) -> Result<Self::Value, E> {
                Number::from_f64(value)
                    .map(|number| UniqueValue(Value::Number(number)))
                    .ok_or_else(|| E::custom("non-finite JSON number"))
            }

            fn visit_str<E: de::Error>(self, value: &str) -> Result<Self::Value, E> {
                Ok(UniqueValue(Value::String(value.to_owned())))
            }

            fn visit_string<E: de::Error>(self, value: String) -> Result<Self::Value, E> {
                Ok(UniqueValue(Value::String(value)))
            }

            fn visit_unit<E: de::Error>(self) -> Result<Self::Value, E> {
                Ok(UniqueValue(Value::Null))
            }

            fn visit_seq<A: SeqAccess<'de>>(
                self,
                mut sequence: A,
            ) -> Result<Self::Value, A::Error> {
                let mut values = Vec::new();
                while let Some(value) = sequence.next_element::<UniqueValue>()? {
                    values.push(value.0);
                }
                Ok(UniqueValue(Value::Array(values)))
            }

            fn visit_map<A: MapAccess<'de>>(self, mut object: A) -> Result<Self::Value, A::Error> {
                let mut values = Map::new();
                while let Some(key) = object.next_key::<String>()? {
                    match values.entry(key) {
                        Entry::Occupied(_) => {
                            // Do not expose source keys or values in errors.
                            return Err(de::Error::custom("duplicate JSON object key"));
                        }
                        Entry::Vacant(entry) => {
                            entry.insert(object.next_value::<UniqueValue>()?.0);
                        }
                    }
                }
                Ok(UniqueValue(Value::Object(values)))
            }
        }

        deserializer.deserialize_any(ValueVisitor)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn valid_json_retains_types_values_and_independent_object_keys() {
        for source in [
            r#"{"a":1,"nested":[{"a":2},{"a":3}],"text":"日本語\n\u0061"}"#,
            r#"[null,true,false,-9223372036854775808,18446744073709551615,1.5,-0.0,1e-40,{},[]]"#,
        ] {
            assert_eq!(
                parse(source.as_bytes()).unwrap(),
                serde_json::from_str::<Value>(source).unwrap()
            );
        }
    }

    #[test]
    fn duplicate_keys_are_rejected_at_every_level_including_escaped_keys() {
        for source in [
            r#"{"result":[1],"result":[]}"#,
            r#"{"a":{"deadline":"old","deadline":"new"}}"#,
            r#"[{"pages":[{"page_number":2,"page_number":1}]}]"#,
            r#"{"title":"old","\u0074itle":"new"}"#,
        ] {
            assert!(parse(source.as_bytes()).is_err(), "{source}");
        }
    }

    #[test]
    fn numeric_depth_and_complete_document_limits_still_apply() {
        for source in ["{\"x\":NaN}", "{\"x\":1e400}", "{}{}", "{\"x\":1} trailing"] {
            assert!(parse(source.as_bytes()).is_err());
        }
        let deep = format!("{}0{}", "[".repeat(500), "]".repeat(500));
        assert!(parse(deep.as_bytes()).is_err());
    }
}
