# TODO: Load these from a config file (like site_config.json) so that they are customizable

TEMPLATE_ORDER_GREETINGS = "HXf7b41ed33a0f6bf280b8aab4b9862b5c"
TEMPLATE_TECHNICIAN_ASSIGNMENT_ACCEPTED = "HXdf7ccb428ee2161ee3c3e804c6a0c41e"
TEMPLATE_ORDER_COMPLETE = "HXc532e54549e0a4655f65fd379988a9f6"
TEMPLATE_SALES_INVOICE = "HXa2d1c0890e64450d7f9bffcb11683b41"
TEMPLATE_REACH_OUT_MESSAGE = "HX5edfd4af77fea1daf05e7f073ab90bbe"
# Variables: customer_name, amount, order_id, payment_link
TEMPLATE_PAYMENT_RECEIVED = "HX6ae1d65ddca4d021ce69025d3b6413b5"

# Realtor versions of the ticket notifications, worded for someone who is the realtor on a ticket rather
# than its customer. Variables: realtor_name, customer_name, order_id, plus the customer template's own.
# An empty ID makes realtors get the customer template instead.
TEMPLATE_REALTOR_ORDER_GREETINGS = "HX35dec101348aebd81f3cb43c970cffa9"
TEMPLATE_REALTOR_TECHNICIAN_ASSIGNMENT_ACCEPTED = "HX5da53b0a6a1c97e785207497d0dcdb1e"
TEMPLATE_REALTOR_ORDER_COMPLETE = "HXf29688c19c947dbb7c8f73c3bec912c7"
