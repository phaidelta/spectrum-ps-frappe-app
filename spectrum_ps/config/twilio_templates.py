# TODO: Load these from a config file (like site_config.json) so that they are customizable

TEMPLATE_ORDER_GREETINGS = "HXf7b41ed33a0f6bf280b8aab4b9862b5c"
TEMPLATE_TECHNICIAN_ASSIGNMENT_ACCEPTED = "HXdf7ccb428ee2161ee3c3e804c6a0c41e"
TEMPLATE_ORDER_COMPLETE = "HXc532e54549e0a4655f65fd379988a9f6"
TEMPLATE_SALES_INVOICE = "HXa2d1c0890e64450d7f9bffcb11683b41"
TEMPLATE_REACH_OUT_MESSAGE = "HX5edfd4af77fea1daf05e7f073ab90bbe"
# Variables: customer_name, amount, order_id, payment_link
# TODO: set the HX id once the template is approved in Twilio. Until then, payment messages are skipped
# and an error is logged.
TEMPLATE_PAYMENT_RECEIVED = ""
